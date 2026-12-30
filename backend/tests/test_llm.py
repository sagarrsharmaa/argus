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

from argus import llm
from argus.llm import AnthropicProvider, ClaudeCliProvider, LLMError, make_provider
from argus.settings import Settings, get_settings

SCHEMA = {"type": "object"}


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm, "RETRY_DELAY_S", 0)


def fake_cli(tmp_path: Path, body: str) -> str:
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
    return str(script)


def calls(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "calls"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def cli(tmp_path: Path, body: str, model: str = "m") -> ClaudeCliProvider:
    return ClaudeCliProvider(fake_cli(tmp_path, body), model, tmp_path / "cache")


OK = "print(json.dumps({'is_error': False, 'structured_output': {'n': 1}}))"


def test_cli_runs_isolated_and_the_second_reply_is_marked_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VOQALIZE_SECRET_KEY", "sk_secret")
    monkeypatch.setenv("CLAUDE_EFFORT", "max")
    provider = cli(tmp_path, OK)
    first = asyncio.run(provider.complete("sys", "hi $(touch x)", SCHEMA))
    second = asyncio.run(provider.complete("sys", "hi $(touch x)", SCHEMA))
    assert (first.data, first.cached) == ({"n": 1}, False)
    assert (second.data, second.cached) == ({"n": 1}, True)
    [call] = calls(tmp_path)
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(argv)
    assert call["stdin"] == "hi $(touch x)" and "hi $(touch x)" not in argv
    assert call["cwd_files"] == []
    assert not {"VOQALIZE_SECRET_KEY", "CLAUDE_EFFORT"} & set(call["env"])


def test_cache_key_covers_every_input(tmp_path: Path) -> None:
    provider = cli(tmp_path, OK)
    inputs = [("s", "p", SCHEMA), ("s2", "p", SCHEMA), ("s", "p2", SCHEMA), ("s", "p", {})]
    for args in inputs:
        assert not asyncio.run(provider.complete(*args)).cached
    other_model = ClaudeCliProvider(str(tmp_path / "claude"), "m2", tmp_path / "cache")
    assert not asyncio.run(other_model.complete(*inputs[0])).cached
    assert len(calls(tmp_path)) == 5


@pytest.mark.parametrize(
    "body",
    [
        "print(json.dumps({'is_error': True, 'result': 'limit reached'}))",
        "print(json.dumps({'is_error': False, 'result': 'plain text'}))",
        "print('not json')",
        "sys.exit(3)",
    ],
)
def test_cli_failure_is_retried_once_then_raised_and_never_cached(
    tmp_path: Path, body: str
) -> None:
    provider = cli(tmp_path, body)
    with pytest.raises(LLMError):
        asyncio.run(provider.complete("s", "p", SCHEMA))
    assert len(calls(tmp_path)) == 2
    assert not (tmp_path / "cache").exists()


def test_cli_timeout_is_an_error_and_kills_the_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm, "TIMEOUT_S", 0.5)
    late = tmp_path / "late"
    provider = cli(tmp_path, f"time.sleep(2); open({str(late)!r}, 'w')")
    with pytest.raises(LLMError, match="in time"):
        asyncio.run(provider.complete("s", "p", SCHEMA))
    time.sleep(2)
    assert not late.exists()


def test_at_most_two_cli_processes_run_at_once(tmp_path: Path) -> None:
    log = tmp_path / "log"
    body = f"""
f = open({str(log)!r}, 'a', buffering=1)
f.write('+'); f.flush(); time.sleep(0.2); f.write('-'); f.flush()
""" + OK  # fmt: skip
    script = fake_cli(tmp_path, body)
    providers = [ClaudeCliProvider(script, f"m{i}", tmp_path / "cache") for i in range(5)]

    async def run_all() -> None:
        await asyncio.gather(*(p.complete("s", "p", SCHEMA) for p in providers))

    asyncio.run(run_all())
    running = peak = 0
    for mark in log.read_text():
        running += 1 if mark == "+" else -1
        peak = max(peak, running)
    assert peak == 2


# ---------- Anthropic API: the real SDK over a fake transport ----------


def api(tmp_path: Path, responses: list[httpx2.Response], seen: list[dict]) -> AnthropicProvider:
    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return responses[len(seen) - 1]

    client = anthropic.AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handle)),
    )
    return AnthropicProvider("test", "claude-opus-5-6", tmp_path / "cache", client)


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


def test_api_sends_the_schema_and_parses_the_answer(tmp_path: Path) -> None:
    seen: list[dict] = []
    provider = api(tmp_path, [message('{"n": 2}')], seen)
    assert asyncio.run(provider.complete("s", "p", SCHEMA)).data == {"n": 2}
    assert asyncio.run(provider.complete("s", "p", SCHEMA)).cached
    [body] = seen
    assert body["model"] == "claude-opus-5-6" and body["system"] == "s"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}


def test_api_retries_an_unusable_answer_once(tmp_path: Path) -> None:
    seen: list[dict] = []
    provider = api(tmp_path, [message("", "schema_enforcement_failed"), message('{"n": 3}')], seen)
    assert asyncio.run(provider.complete("s", "p", SCHEMA)).data == {"n": 3}


@pytest.mark.parametrize(
    "response",
    [
        message("", "refusal"),
        httpx2.Response(401, json={"error": {"type": "authentication_error", "message": "x"}}),
        httpx2.Response(400, json={"error": {"type": "invalid_request_error", "message": "x"}}),
    ],
)
def test_api_does_not_retry_what_cannot_succeed(tmp_path: Path, response: httpx2.Response) -> None:
    seen: list[dict] = []
    with pytest.raises(LLMError):
        asyncio.run(api(tmp_path, [response], seen).complete("s", "p", SCHEMA))
    assert len(seen) == 1


# ---------- Choice of provider ----------


def test_provider_order_and_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm, "find_cli", lambda: "/bin/claude")
    api_provider = make_provider(Settings(anthropic_api_key="k"))
    assert api_provider.info.label == "claude-opus-5-6 via Anthropic API"
    assert make_provider(Settings()).info.label == "claude-haiku-5-5 via Claude CLI"
    assert make_provider(Settings(argus_model="x"), model="y").info.model == "y"
    assert make_provider(Settings(argus_provider="offline", anthropic_api_key="k")) is None
    forced = make_provider(Settings(argus_provider="claude_cli", anthropic_api_key="k"))
    assert forced.info.kind == "claude_cli"
    monkeypatch.setattr(llm, "find_cli", lambda: None)
    assert make_provider(Settings()) is None


@pytest.mark.parametrize("choice", ["anthropic_api", "claude_cli"])
def test_forced_provider_that_is_missing_is_an_error(
    monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    monkeypatch.setattr(llm, "find_cli", lambda: None)
    with pytest.raises(LLMError):
        make_provider(Settings(argus_provider=choice))


def test_settings_read_env_file_and_hide_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=sk-secret\nARGUS_PROVIDER=\nVOQALIZE_SECRET_KEY=sk_voice\n")
    monkeypatch.setenv("ARGUS_MODEL", "from-env")
    settings = get_settings(env)
    assert settings.anthropic_api_key == "sk-secret"
    assert settings.argus_provider == "auto" and settings.argus_model == "from-env"
    assert "secret" not in repr(settings).replace("voqalize_secret_key", "")
    assert "sk_voice" not in f"{settings!r}{settings}"
