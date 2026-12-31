"""The model providers, with a fake claude program and a fake API. No model is called."""

import asyncio
import json
import stat
import sys
import time
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from blackbox import llm
from blackbox.llm import AnthropicProvider, ClaudeCliProvider, LLMError, ai_info, make_provider
from blackbox.settings import Settings, get_settings

SCHEMA = {"type": "object"}
OK = "print(json.dumps({'is_error': False, 'structured_output': {'n': 1}}))"


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm, "RETRY_DELAY_S", 0)


def cli(tmp_path: Path, body: str) -> ClaudeCliProvider:
    """A stand-in for the claude program. It logs each call next to itself."""
    script = tmp_path / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, time\n"
        "call = {'argv': sys.argv[1:], 'stdin': sys.stdin.read(),\n"
        "        'cwd_files': os.listdir('.'), 'env': dict(os.environ)}\n"
        f"open({str(tmp_path / 'calls')!r}, 'a').write(json.dumps(call) + '\\n')\n" + body
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return ClaudeCliProvider(str(script), "m")


def calls(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]


def test_cli_runs_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOQALIZE_SECRET_KEY", "sk_secret")
    monkeypatch.setenv("CLAUDE_EFFORT", "max")
    assert asyncio.run(cli(tmp_path, OK).complete("sys", "hi $(touch x)", SCHEMA)) == {"n": 1}
    [call] = calls(tmp_path)
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(argv)
    assert call["stdin"] == "hi $(touch x)" and "hi $(touch x)" not in argv
    assert call["cwd_files"] == []
    assert not {"VOQALIZE_SECRET_KEY", "CLAUDE_EFFORT"} & set(call["env"])


@pytest.mark.parametrize(
    "body",
    [
        "print(json.dumps({'is_error': True, 'result': 'limit reached'}))",
        "print(json.dumps({'is_error': False, 'result': 'plain text'}))",
        "print('not json')",
        "sys.exit(3)",
    ],
)
def test_cli_failure_is_retried_once_then_raised(tmp_path: Path, body: str) -> None:
    with pytest.raises(LLMError):
        asyncio.run(cli(tmp_path, body).complete("s", "p", SCHEMA))
    assert len(calls(tmp_path)) == 2


def test_what_the_cli_says_about_an_error_is_logged_and_not_shown(tmp_path: Path, caplog) -> None:
    body = "print(json.dumps({'is_error': True, 'result': 'no credit for me@home.test'}))"
    with pytest.raises(LLMError) as error:
        asyncio.run(cli(tmp_path, body).complete("s", "p", SCHEMA))
    assert str(error.value) == "The Claude CLI failed. The server log says why."
    assert "me@home.test" in caplog.text


def test_a_cancelled_question_kills_the_process(tmp_path: Path) -> None:
    late = tmp_path / "late"
    provider = cli(tmp_path, f"time.sleep(2); open({str(late)!r}, 'w')")

    async def ask() -> None:
        async with asyncio.timeout(0.5):
            await provider.complete("s", "p", SCHEMA)

    with pytest.raises(TimeoutError):
        asyncio.run(ask())
    time.sleep(2)
    assert not late.exists()


def api(responses: list[httpx2.Response], seen: list[dict]) -> AnthropicProvider:
    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return responses[len(seen) - 1]

    client = anthropic.AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handle)),
    )
    return AnthropicProvider("test", "claude-opus-5-6", client)


def message(text: str, stop_reason: str = "end_turn") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-6",
            "content": [{"type": "text", "text": text}] if text else [],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


def test_api_sends_the_schema_and_retries_an_unusable_answer_once() -> None:
    seen: list[dict] = []
    provider = api([message("", "schema_enforcement_failed"), message('{"n": 3}')], seen)
    assert asyncio.run(provider.complete("s", "p", SCHEMA)) == {"n": 3}
    assert len(seen) == 2
    assert seen[0]["model"] == "claude-opus-5-6" and seen[0]["system"] == "s"
    assert seen[0]["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}


@pytest.mark.parametrize(
    "response",
    [
        message("", "refusal"),
        httpx2.Response(401, json={"error": {"type": "authentication_error", "message": "x"}}),
        httpx2.Response(400, json={"error": {"type": "invalid_request_error", "message": "x"}}),
    ],
)
def test_api_does_not_retry_what_cannot_succeed(response: httpx2.Response) -> None:
    seen: list[dict] = []
    with pytest.raises(LLMError):
        asyncio.run(api([response], seen).complete("s", "p", SCHEMA))
    assert len(seen) == 1


def test_provider_order_and_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm, "find_cli", lambda: "/bin/claude")
    keyed = make_provider(Settings(anthropic_api_key="k"))
    assert ai_info(keyed).label == "claude-opus-5-6 via Anthropic API"
    assert ai_info(make_provider(Settings())).label == "claude-haiku-5-5 via Claude CLI"
    assert ai_info(make_provider(Settings(blackbox_model="x"))).model == "x"
    assert make_provider(Settings(blackbox_provider="offline", anthropic_api_key="k")) is None
    monkeypatch.setattr(llm, "find_cli", lambda: None)
    assert ai_info(make_provider(Settings())).ai is False


@pytest.mark.parametrize("choice", ["anthropic_api", "claude_cli"])
def test_forced_provider_that_is_missing_is_an_error(
    monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    monkeypatch.setattr(llm, "find_cli", lambda: None)
    with pytest.raises(LLMError):
        make_provider(Settings(blackbox_provider=choice))


def test_settings_read_env_file_and_hide_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "ANTHROPIC_API_KEY=sk-secret\nBLACKBOX_SPEED=8\nBLACKBOX_PORT=\nVOQALIZE_SECRET_KEY=sk_v\n"
    )
    monkeypatch.setenv("BLACKBOX_MODEL", "from-env")
    settings = get_settings(env)
    assert settings.anthropic_api_key == "sk-secret" and settings.blackbox_model == "from-env"
    assert settings.blackbox_speed == 8 and settings.blackbox_port == 8000
    shown = f"{settings!r}{settings}"
    assert "sk-secret" not in shown and "sk_v" not in shown
    monkeypatch.setenv("BLACKBOX_SPEED", "1000")
    with pytest.raises(ValueError):
        get_settings(env)
