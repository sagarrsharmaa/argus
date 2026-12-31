"""LLM providers: Anthropic API, or the local Claude CLI with every tool disabled.

There is no silent fallback: a provider that fails raises LLMError. Nothing is cached, because
the shop is different at every question.
"""

import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any, Protocol
from weakref import WeakKeyDictionary

import anthropic

from blackbox.schemas import AiInfo
from blackbox.settings import Settings

log = logging.getLogger(__name__)

TIMEOUT_S = 90.0
RETRY_DELAY_S = 1.0
MAX_CLI_PROCESSES = 2
MAX_TOKENS = 16_000
EFFORT = "medium"  # fixed, so the owner's own CLI settings cannot change a result
API_MODEL = "claude-opus-5-6"
CLI_MODEL = "claude-haiku-5-5"
OFFLINE_INFO = AiInfo(ai=False, model=None, label="NO AI: fixed answers only")
# The CLI child gets only these variables: no API keys, and none of a parent session's settings.
CLI_ENV = (
    "HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TMPDIR",
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
)  # fmt: skip


class LLMError(Exception):
    """The message is safe to show to a user."""

    def __init__(self, message: str, *, retry: bool = True) -> None:
        super().__init__(message)
        self.retry = retry


class Provider(Protocol):
    info: AiInfo

    async def complete(
        self, system: str, prompt: str, schema: dict[str, Any]
    ) -> dict[str, Any]: ...


async def _with_retry(call: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    try:
        return await call()
    except LLMError as error:
        if not error.retry:
            raise
        log.warning("LLM call failed, retrying once: %s", error)
    await asyncio.sleep(RETRY_DELAY_S)
    return await call()


class AnthropicProvider:
    """No refusal fallback to another model: the label must name the model that answered."""

    def __init__(
        self, api_key: str, model: str, client: anthropic.AsyncAnthropic | None = None
    ) -> None:
        self.info = AiInfo(ai=True, model=model, label=f"{model} via Anthropic API")
        self._model = model
        # Retrying is done in _with_retry, so the SDK must not multiply it.
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key, timeout=TIMEOUT_S, max_retries=0
        )

    async def complete(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        return await _with_retry(lambda: self._call(system, prompt, schema))

    async def _call(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        try:
            async with asyncio.timeout(TIMEOUT_S):
                response = await self._client.messages.create(
                    model=self._model,
                    max_tokens=MAX_TOKENS,
                    system=system,
                    messages=[{"role": "user", "content": prompt}],
                    output_config={
                        "effort": EFFORT,
                        "format": {"type": "json_schema", "schema": schema},
                    },
                )
        except (TimeoutError, anthropic.APITimeoutError) as error:
            raise LLMError("The model did not answer in time.") from error
        except anthropic.AuthenticationError as error:
            raise LLMError("The Anthropic API key was rejected.", retry=False) from error
        except anthropic.RateLimitError as error:
            raise LLMError("The Anthropic API rate limit was reached.") from error
        except anthropic.APIStatusError as error:
            raise LLMError(
                f"The Anthropic API returned an error ({error.status_code}).",
                retry=error.status_code >= 500,
            ) from error
        except anthropic.APIConnectionError as error:
            raise LLMError("The Anthropic API could not be reached.") from error

        if response.stop_reason == "refusal":
            raise LLMError("The model declined to answer.", retry=False)
        texts = [block.text for block in response.content if block.type == "text"]
        if response.stop_reason != "end_turn" or not texts:
            raise LLMError(f"The model gave no usable answer ({response.stop_reason}).")
        return _parse_object(texts[-1])


class ClaudeCliProvider:
    def __init__(self, executable: str, model: str) -> None:
        self.info = AiInfo(ai=True, model=model, label=f"{model} via Claude CLI")
        self._executable = executable
        self._model = model

    async def complete(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        return await _with_retry(lambda: self._call(system, prompt, schema))

    async def _call(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        async with _cli_slots():
            output, code = await self._run(system, prompt, schema)
        try:
            result = _parse_object(output.decode())
        except (UnicodeDecodeError, LLMError) as error:
            raise LLMError(f"The Claude CLI gave no usable answer (exit code {code}).") from error
        if code != 0 or result.get("is_error"):
            # It may name the account or a path, and the message below reaches the screen.
            detail = str(result.get("result") or result.get("subtype") or "no details")[:200]
            log.warning("the Claude CLI failed (exit code %s): %r", code, detail)
            raise LLMError("The Claude CLI failed. The server log says why.")
        data = result.get("structured_output")
        if not isinstance(data, dict):
            raise LLMError("The Claude CLI returned no structured answer.")
        return data

    async def _run(self, system: str, prompt: str, schema: dict[str, Any]) -> tuple[bytes, int]:
        """The prompt goes through stdin, never through a shell or the argument list."""
        command = [
            self._executable, "-p",
            "--model", self._model,
            "--effort", EFFORT,
            "--tools", "",
            "--safe-mode",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--output-format", "json",
            "--system-prompt", system,
            "--json-schema", json.dumps(schema),
        ]  # fmt: skip
        with tempfile.TemporaryDirectory(prefix="blackbox-llm-") as empty_dir:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=empty_dir,
                env=_cli_env(),
            )
            try:
                async with asyncio.timeout(TIMEOUT_S):
                    output, _ = await process.communicate(prompt.encode())
            except TimeoutError as error:
                raise LLMError("The model did not answer in time.") from error
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        return output, process.returncode or 0


_slots: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()


def _cli_slots() -> asyncio.Semaphore:
    """One limit for all providers. A semaphore belongs to one event loop, hence the dictionary."""
    return _slots.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(MAX_CLI_PROCESSES))


def _cli_env() -> dict[str, str]:
    return {name: os.environ[name] for name in CLI_ENV if name in os.environ}


def _parse_object(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise LLMError("The model's answer was not valid JSON.") from error
    if not isinstance(data, dict):
        raise LLMError("The model's answer was not a JSON object.")
    return data


@lru_cache(maxsize=1)
def find_cli() -> str | None:
    """Path of an installed and logged-in Claude CLI. Checked once per process, without a call."""
    executable = shutil.which("claude")
    if executable is None:
        return None
    try:
        status = subprocess.run(
            [executable, "auth", "status", "--json"],
            capture_output=True, timeout=15, env=_cli_env(), check=False,
        )  # fmt: skip
        logged_in = json.loads(status.stdout).get("loggedIn") is True
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return None
    return executable if logged_in else None


def make_provider(settings: Settings) -> Provider | None:
    """None means offline. A forced provider that is unavailable is an LLMError, not a fallback."""
    choice = settings.blackbox_provider
    model = settings.blackbox_model
    if choice == "offline":
        return None
    if choice == "anthropic_api" and not settings.anthropic_api_key:
        raise LLMError("BLACKBOX_PROVIDER is anthropic_api but ANTHROPIC_API_KEY is empty.")
    if choice != "claude_cli" and settings.anthropic_api_key:
        return AnthropicProvider(settings.anthropic_api_key, model or API_MODEL)
    executable = find_cli()
    if executable:
        return ClaudeCliProvider(executable, model or CLI_MODEL)
    if choice == "claude_cli":
        raise LLMError("BLACKBOX_PROVIDER is claude_cli but no logged-in claude CLI was found.")
    return None


def ai_info(provider: Provider | None) -> AiInfo:
    return provider.info if provider else OFFLINE_INFO
