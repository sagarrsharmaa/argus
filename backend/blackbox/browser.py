"""The shop inside a web worker (Pyodide): one private shop per tab, fixed rules, no server.

frontend/src/public/worker.ts is the only caller. A tab has no processes, no threads and no AI, so
importing this module replaces the modules that need them, and `start` replaces two asyncio
functions. Never do either in a process that also runs the server.
"""

import asyncio
import logging
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

# Only an AI provider needs these two, and there is none here.
sys.modules.setdefault("anthropic", SimpleNamespace(AsyncAnthropic=object))
sys.modules.setdefault("dotenv", SimpleNamespace(dotenv_values=dict))


class _NoSearch:
    """What runtime.py uses of blackbox.discover.Search, which needs processes of its own."""

    discovery = None
    running = False

    def __init__(self, *_: object) -> None: ...

    def stop(self, *_: object) -> None: ...

    def clear(self) -> None: ...

    def shop_broken(self, _: object) -> None: ...


sys.modules.setdefault(
    "blackbox.discover",
    SimpleNamespace(Search=_NoSearch, ShopBusy=type("ShopBusy", (Exception,), {}), SHOP_CHANGED=""),
)

from pydantic import BaseModel, ValidationError  # noqa: E402

from blackbox.casework import Detective, NoIncident, ProposalError  # noqa: E402
from blackbox.catalog import system_info  # noqa: E402
from blackbox.live import shop_config  # noqa: E402
from blackbox.llm import OFFLINE_INFO  # noqa: E402
from blackbox.runtime import FaultsActive, Runtime  # noqa: E402
from blackbox.schemas import (  # noqa: E402
    BreakRequest,
    ControlRequest,
    DecisionRequest,
    DiscoverRequest,
    ErrorBody,
    ErrorResponse,
    Health,
    InvestigateRequest,
    State,
    VoiceStatus,
)

log = logging.getLogger(__name__)

NO_VOICE = VoiceStatus(configured=False, reason="This public copy has no voice.")
NO_DISCOVERY = "This public copy cannot search for new weaknesses. The full version can."


async def _in_line(work: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """asyncio.to_thread without a thread. Whatever is waiting gets its turn first."""
    await asyncio.sleep(0)
    return work(*args, **kwargs)


def _reply(status: int, body: BaseModel | None = None) -> str:
    return f'{{"status":{status},"body":{body.model_dump_json() if body else "{}"}}}'


def _refusal(status: int, code: str, message: str) -> str:
    return _reply(status, ErrorResponse(error=ErrorBody(code=code, message=message)))


class BrowserShop(Runtime):
    def __init__(self, send: Callable[[str], None], speed: float = 4.0) -> None:
        self._send = send
        super().__init__(speed, detective=Detective(None))
        self.viewers = 1  # the tab itself, until the page says that it was hidden for long

    def _publish(self) -> State:
        """Sent from here and not from a task, which could not run during an investigation."""
        state = super()._publish()
        self._send(state.model_dump_json())
        return state

    def answer(self, name: str, body: str, proposal_id: str = "") -> str:
        """What api.py answers to the same request, as {"status", "body"}. The new state is sent
        like every other one, so the body of a success is empty."""
        try:
            return self._answer(name, body, proposal_id)
        except ProposalError as error:
            return _refusal(409, error.code, str(error))
        except FaultsActive:
            return _refusal(409, "faults_active", "The shop is being broken already.")
        except NoIncident:
            return _refusal(
                409, "no_incident", "Customers are being served, so there is nothing to find."
            )
        except ValidationError as error:
            first = error.errors()[0]  # never echo the input itself
            where = ".".join(str(part) for part in first["loc"])
            return _refusal(422, "invalid_request", f"{where}: {first['msg']}".lstrip(": "))
        except Exception:
            log.exception("a request failed")
            return _refusal(500, "internal_error", "Something failed. Start over to go on.")

    def _answer(self, name: str, body: str, proposal_id: str) -> str:
        match name:
            case "system":
                return _reply(200, system_info(shop_config()))
            case "health":
                return _reply(200, Health(status="ok", ai=OFFLINE_INFO, voice=NO_VOICE))
            case "control":
                self.control(ControlRequest.model_validate_json(body).action)
            case "break":
                faults = BreakRequest.model_validate_json(body).faults
                try:
                    self.break_shop(faults)
                except ValueError as error:  # its texts are written for people, as in api.py
                    return _refusal(422, "invalid_request", str(error))
            case "investigate":
                InvestigateRequest.model_validate_json(body)
                self.investigate(may_wait=True)
            case "approve" | "decline":
                seen = DecisionRequest.model_validate_json(body)
                decide = self.approve if name == "approve" else self.decline
                decide(proposal_id, seen.run_id, seen.revision)
            case "shown" | "hidden":  # like opening and closing the server's stream
                self.viewers = 1 if name == "shown" else 0
            case "discover":
                DiscoverRequest.model_validate_json(body)
                return _refusal(409, "not_available", NO_DISCOVERY)
            case _:
                return _refusal(404, "not_found", "Not Found")
        return _reply(200)


def start(send: Callable[[str], None], stopped: Callable[[], None]) -> BrowserShop:
    """Call once, in the worker. `send` gets every state, `stopped` is called if the shop ends."""
    asyncio.to_thread = _in_line
    loop = asyncio.get_event_loop()
    # Everything runs on the loop already. At once, so that each step shows before the next begins.
    loop.call_soon_threadsafe = lambda call, *args, **_: call(*args)
    shop = BrowserShop(send)

    def ended(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            log.error("the shop stopped", exc_info=task.exception())
            stopped()

    shop.task = loop.create_task(shop.run())  # kept here, or it could be collected
    shop.task.add_done_callback(ended)
    return shop
