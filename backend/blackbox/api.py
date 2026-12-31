"""HTTP API on 127.0.0.1. The shop it breaks is simulated; nothing real is touched.

Run: uv run python -m blackbox.api
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from types import FrameType
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from blackbox.casework import Detective, NoIncident, ProposalError
from blackbox.catalog import system_info
from blackbox.discover import ShopBusy
from blackbox.live import shop_config
from blackbox.llm import ai_info, make_provider
from blackbox.runtime import FaultsActive, Runtime
from blackbox.schemas import (
    BreakRequest,
    ControlRequest,
    DecisionRequest,
    DiscoverRequest,
    ErrorBody,
    ErrorResponse,
    Health,
    InvestigateRequest,
    State,
    SystemInfo,
    VoiceSessionRequest,
)
from blackbox.settings import ROOT, Settings, get_settings
from blackbox.voice import voice_status

DIST_DIR = ROOT / "frontend/dist"
VOQALIZE_URL = "https://signal.voqalize.com/api/v1/sessions.connect"

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
DEV_PORT = 5173
MAX_BODY_BYTES = 64_000
PING_S = 15


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def error_response(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status)


class LocalOnly:
    """Refuses foreign hosts, cross-site writes and large bodies before any route runs."""

    def __init__(self, app: ASGIApp, port: int) -> None:
        self.app = app
        self.origins = {f"http://{host}:{p}" for host in LOCAL_HOSTS for p in (DEV_PORT, port)}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refusal = self.refusal(Request(scope))
        if refusal:
            await refusal(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                ]
            await send(message)

        await self.app(scope, receive, send_with_headers)

    def refusal(self, request: Request) -> JSONResponse | None:
        headers = request.headers
        try:
            host = urlsplit(f"//{headers.get('host', '')}").hostname
        except ValueError:
            host = None
        if host not in LOCAL_HOSTS:
            return error_response(403, "forbidden_origin", "This host name is not allowed.")
        if request.method in ("GET", "HEAD"):
            return None
        if headers.get("origin") not in self.origins:
            return error_response(403, "forbidden_origin", "This origin is not allowed.")
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return error_response(422, "invalid_request", "Send JSON as application/json.")
        length = headers.get("content-length", "")
        if "transfer-encoding" in headers or not re.fullmatch(r"[0-9]{1,9}", length):
            return error_response(422, "invalid_request", "A Content-Length header is needed.")
        if int(length) > MAX_BODY_BYTES:
            return error_response(422, "invalid_request", "The request is too large.")
        return None


async def sse(runtime: Runtime) -> AsyncIterator[str]:
    """Every message is the whole state, so a client that missed some has missed nothing."""
    sent = 0
    runtime.viewers += 1
    try:
        while not runtime.stopped:
            changed = runtime.changed  # taken before reading, so no change can be missed
            state = runtime.state
            if state.version != sent:
                sent = state.version
                yield f"data: {state.model_dump_json()}\n\n"
            try:
                async with asyncio.timeout(PING_S):
                    await changed.wait()
            except TimeoutError:
                yield ": ping\n\n"
    finally:
        runtime.viewers -= 1


def create_app(settings: Settings | None = None, runtime: Runtime | None = None) -> FastAPI:
    settings = settings or get_settings()
    provider = make_provider(settings)
    runtime = runtime or Runtime(settings.blackbox_speed, detective=Detective(provider))
    ai = ai_info(provider)
    system = system_info(shop_config())

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(runtime.run())
        yield
        runtime.stop()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    app = FastAPI(
        title="BLACKBOX", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.runtime = runtime
    app.add_middleware(LocalOnly, port=settings.blackbox_port)

    @app.exception_handler(ApiError)
    async def on_api_error(_: Request, error: ApiError) -> JSONResponse:
        return error_response(error.status, error.code, error.message)

    @app.exception_handler(ProposalError)
    async def on_refused(_: Request, error: ProposalError) -> JSONResponse:
        return error_response(409, error.code, str(error))

    @app.exception_handler(RequestValidationError)
    async def on_invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        first = error.errors()[0]  # never echo the input itself
        where = ".".join(str(part) for part in first["loc"] if part != "body")
        return error_response(422, "invalid_request", f"{where}: {first['msg']}".lstrip(": "))

    @app.exception_handler(HTTPException)
    async def on_http_error(_: Request, error: HTTPException) -> JSONResponse:
        code = "not_found" if error.status_code == 404 else "invalid_request"
        return error_response(error.status_code, code, str(error.detail))

    @app.exception_handler(Exception)
    async def on_crash(_: Request, error: Exception) -> JSONResponse:
        return error_response(500, "internal_error", "Something failed. See the server log.")

    @app.get("/api/health")
    async def health() -> Health:
        return Health(status="ok", ai=ai, voice=voice_status(settings))

    @app.get("/api/system")
    async def get_system() -> SystemInfo:
        return system

    @app.get("/api/state")
    async def get_state() -> State:
        return runtime.state

    @app.get("/api/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(
            sse(runtime), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.post("/api/control")
    async def control(request: ControlRequest) -> State:
        return runtime.control(request.action)

    @app.post("/api/break")
    async def break_shop(request: BreakRequest) -> State:
        try:
            return runtime.break_shop(request.faults)
        except FaultsActive:
            raise ApiError(409, "faults_active", "The shop is being broken already.") from None
        except ValueError as error:
            raise ApiError(422, "invalid_request", str(error)) from None

    @app.post("/api/discover")
    async def discover(request: DiscoverRequest) -> State:
        try:
            return runtime.discover(request.action)
        except ShopBusy:
            raise ApiError(409, "shop_busy", "The shop must be healthy first.") from None

    @app.post("/api/investigate")
    async def investigate(_: InvestigateRequest) -> State:
        try:
            return runtime.investigate(may_wait=True)
        except NoIncident:
            raise ApiError(
                409, "no_incident", "Customers are being served, so there is nothing to find."
            ) from None

    @app.post("/api/proposals/{proposal_id}/approve")
    async def approve(proposal_id: str, request: DecisionRequest) -> State:
        return runtime.approve(proposal_id, request.run_id, request.revision)

    @app.post("/api/proposals/{proposal_id}/decline")
    async def decline(proposal_id: str, request: DecisionRequest) -> State:
        return runtime.decline(proposal_id, request.run_id, request.revision)

    @app.post("/api/voice/session")
    async def start_voice(_: VoiceSessionRequest) -> Response:
        status = voice_status(settings)
        if not status.configured:
            raise ApiError(503, "voice_not_configured", status.reason)
        try:
            async with httpx.AsyncClient(timeout=15) as http:
                reply = await http.post(
                    VOQALIZE_URL,
                    headers={"Authorization": f"Bearer {settings.voqalize_secret_key}"},
                    json={
                        "agent_id": settings.voqalize_agent_id,
                        "init": {},
                        "config": {"record": False},
                    },
                )
        except httpx.HTTPError:
            raise ApiError(502, "voice_unreachable", "Voqalize could not be reached.") from None
        return Response(reply.content, status_code=reply.status_code, media_type="application/json")

    if DIST_DIR.is_dir():
        app.mount("/", StaticFiles(directory=DIST_DIR, html=True))
    return app


class Server(uvicorn.Server):
    """Ends the open streams first. Otherwise uvicorn waits for them and then cuts them off."""

    def __init__(self, config: uvicorn.Config, runtime: Runtime) -> None:
        super().__init__(config)
        self._runtime = runtime

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self._runtime.stop()
        super().handle_exit(sig, frame)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    app = create_app(settings)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=settings.blackbox_port, timeout_graceful_shutdown=2
    )
    with suppress(KeyboardInterrupt):  # Ctrl-C is the normal way to stop it
        Server(config, app.state.runtime).run()


if __name__ == "__main__":
    main()
