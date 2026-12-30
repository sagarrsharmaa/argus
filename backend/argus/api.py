"""HTTP API on 127.0.0.1. Containment is simulated: approval changes a status and an audit file.

Run: uv run python -m argus.api
"""

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from argus.agent import run_arm
from argus.llm import LLMError, Provider, make_provider, provider_info
from argus.schemas import (
    Analysis,
    AnalysisCreated,
    AnalysisDone,
    AnalysisRequest,
    ArmError,
    ArmFailed,
    ArmFinished,
    ArmStarted,
    Containment,
    DecisionRequest,
    DetectionReport,
    ErrorBody,
    ErrorResponse,
    EvaluationReport,
    Health,
    Incident,
    IncidentSummary,
    Injection,
    ManipulationReport,
    Mode,
    StreamEvent,
    TextItem,
    VoiceContext,
    VoiceFact,
    VoiceSessionRequest,
)
from argus.settings import ROOT, Settings, get_settings
from argus.voice import voice_status

REPORT_DIR = ROOT / "reports"
AUDIT_PATH = ROOT / "data/cache/audit.jsonl"
DIST_DIR = ROOT / "frontend/dist"
VOQALIZE_URL = "https://signal.voqalize.com/api/v1/sessions.connect"

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
ALLOWED_ORIGINS = {f"http://{host}:{port}" for host in LOCAL_HOSTS for port in (5173, 8000)}
MAX_BODY_BYTES = 64_000  # 2,000 characters fit even when every one is \u-escaped
MAX_ANALYSES = 50
ARM_TIMEOUT_S = 600  # backstop; the provider has its own shorter timeouts
PING_S = 15

log = logging.getLogger("argus.api")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass
class Run:
    analysis: Analysis
    incident: Incident
    compare: bool
    events: list[StreamEvent] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None

    def emit(self, event: StreamEvent) -> None:
        self.events.append(event)
        self.changed.set()
        self.changed = asyncio.Event()

    @property
    def finished(self) -> bool:
        return self.analysis.status != "running"


def with_injection(incident: Incident, injection: Injection | None) -> Incident:
    """Return a copy with the typed text in place. ValueError if the device is not in the group."""
    copy = incident.model_copy(deep=True)
    if injection is None:
        return copy
    if injection.device_id not in copy.group.device_ids:
        raise ValueError("The injection device is not in this incident's group.")
    for item in copy.texts:
        if item.device_id == injection.device_id and item.field == injection.field:
            item.value, item.injected = injection.text, True
            return copy
    highest = max((int(item.id[1:]) for item in copy.texts), default=0)
    copy.texts.append(
        TextItem(
            id=f"T{highest + 1:03d}",
            device_id=injection.device_id,
            field=injection.field,
            value=injection.text,
            injected=True,
        )
    )
    return copy


def error_response(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status)


class LocalOnly:
    """Refuses foreign hosts, cross-site writes and large bodies before any route runs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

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

    @staticmethod
    def refusal(request: Request) -> JSONResponse | None:
        headers = request.headers
        try:
            host = urlsplit(f"//{headers.get('host', '')}").hostname
        except ValueError:
            host = None
        if host not in LOCAL_HOSTS:
            return error_response(403, "forbidden_origin", "This host name is not allowed.")
        if request.method in ("GET", "HEAD"):
            return None
        if headers.get("origin") not in ALLOWED_ORIGINS:
            return error_response(403, "forbidden_origin", "This origin is not allowed.")
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return error_response(422, "invalid_request", "Send JSON as application/json.")
        length = headers.get("content-length", "")
        if "transfer-encoding" in headers or not re.fullmatch(r"[0-9]{1,9}", length):
            return error_response(422, "invalid_request", "A Content-Length header is needed.")
        if int(length) > MAX_BODY_BYTES:
            return error_response(422, "invalid_request", "The request is too large.")
        return None


async def run_analysis(run: Run, provider: Provider | None) -> None:
    async def arm(mode: Mode) -> None:
        run.emit(ArmStarted(mode=mode, provider=provider_info(provider)))

        def emit(event: StreamEvent) -> None:
            if event.type in ("tool_called", "claim_checked"):  # the API owns the lifecycle events
                run.emit(event)

        try:
            async with asyncio.timeout(ARM_TIMEOUT_S):
                result = await run_arm(run.incident, mode, provider, emit)
        except LLMError as error:
            fail(mode, str(error) or "The model call failed.")
        except TimeoutError:
            fail(mode, "The agent did not finish in time.")
        except Exception:
            log.exception("%s arm failed", mode)
            fail(mode, "The agent failed unexpectedly. See the server log.")
        else:
            if result.containment:
                result.containment.proposal_id = f"P-{run.analysis.id}"
            setattr(run.analysis, mode, result)
            run.emit(ArmFinished(mode=mode, result=result))

    def fail(mode: Mode, message: str) -> None:
        run.analysis.errors.append(ArmError(mode=mode, message=message))
        run.emit(ArmFailed(mode=mode, message=message))

    modes: list[Mode] = ["argus", "naive"] if run.compare else ["argus"]
    await asyncio.gather(*(arm(mode) for mode in modes))
    run.analysis.status = "done" if run.analysis.argus else "failed"
    run.emit(AnalysisDone(status=run.analysis.status))


async def sse(run: Run, after: int) -> AsyncIterator[str]:
    while True:
        changed = run.changed  # taken before reading, so no event can be missed
        while after < len(run.events):
            event = run.events[after]
            after += 1
            yield f"id: {after}\ndata: {event.model_dump_json()}\n\n"
            if event.type == "done":
                return
        try:
            async with asyncio.timeout(PING_S):
                await changed.wait()
        except TimeoutError:
            yield ": ping\n\n"


def voice_context(run: Run) -> VoiceContext:
    """Code-written statements only. Claim IDs come from the model, so their form is checked."""
    argus = run.analysis.argus
    if argus is None:
        raise ApiError(409, "not_ready", "ARGUS has not finished this analysis.")
    facts = [
        VoiceFact(
            id=checked.claim.id,
            statement=checked.statement,
            device_ids=checked.claim.device_ids,
            event_ids=[
                i for i in checked.claim.evidence_ids if i not in checked.ignored_evidence_ids
            ],
        )
        for checked in argus.claims
        if checked.status == "verified" and re.fullmatch(r"C[0-9]{1,3}", checked.claim.id)
    ]
    containment = argus.containment
    return VoiceContext(
        analysis_id=run.analysis.id,
        verdict=argus.verdict,
        verdict_reason=argus.verdict_reason,
        facts=facts,
        rejected_count=sum(c.status == "rejected" for c in argus.claims),
        containment_status=containment.status if containment else "none",
        isolate=containment.isolate if containment else [],
    )


def write_audit(run: Run, decided: Containment) -> None:
    entry = {
        "at": decided.decided_at,
        "simulated": True,
        "analysis_id": run.analysis.id,
        "incident_id": run.analysis.incident_id,
        "proposal_id": decided.proposal_id,
        "status": decided.status,
        "operator": decided.decided_by,
        "isolate": decided.isolate,
    }
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_PATH.open("a", encoding="utf-8") as file:
        file.write(json.dumps(entry) + "\n")


def decide(run: Run, request: DecisionRequest) -> Containment:
    """No await in here, so two requests cannot both decide."""
    argus = run.analysis.argus
    if not run.finished or argus is None or argus.containment is None:
        raise ApiError(409, "not_ready", "There is no containment proposal to decide.")
    proposal = argus.containment
    if request.proposal_id != proposal.proposal_id:
        raise ApiError(409, "stale_proposal", "This is not the current proposal.")
    if proposal.status != "pending":
        raise ApiError(409, "already_decided", f"The proposal was already {proposal.status}.")
    operator = request.operator.strip()
    if not operator or not operator.isprintable():
        raise ApiError(422, "invalid_request", "Type the operator's name.")
    decided = proposal.model_copy(
        update={
            "status": "approved" if request.action == "approve" else "rejected",
            "decided_by": operator,
            "decided_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )
    write_audit(run, decided)  # first: a decision that cannot be recorded does not happen
    argus.containment = decided
    return decided


def load_incidents() -> dict[str, Incident]:
    from argus.incidents import load_incidents as load

    return load()


def load_report[T: BaseModel](name: str, model: type[T]) -> T | None:
    path = REPORT_DIR / name
    return model.model_validate_json(path.read_bytes()) if path.exists() else None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    provider = make_provider(settings)
    incidents = load_incidents()
    runs: dict[str, Run] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        for run in runs.values():
            if run.task:
                run.task.cancel()

    app = FastAPI(title="ARGUS", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LocalOnly)

    @app.exception_handler(ApiError)
    async def on_api_error(_: Request, error: ApiError) -> JSONResponse:
        return error_response(error.status, error.code, error.message)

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

    def find_run(analysis_id: str) -> Run:
        if analysis_id not in runs:
            raise ApiError(404, "not_found", "No such analysis. It is lost when the API restarts.")
        return runs[analysis_id]

    def find_incident(incident_id: str) -> Incident:
        if incident_id not in incidents:
            raise ApiError(404, "not_found", f"No incident called '{incident_id[:60]}'.")
        return incidents[incident_id]

    @app.get("/api/health")
    async def health() -> Health:
        return Health(
            status="ok",
            provider=provider_info(provider),
            voice=voice_status(settings),
        )

    @app.get("/api/incidents")
    async def list_incidents() -> list[IncidentSummary]:
        return [
            IncidentSummary(
                id=i.id,
                title=i.title,
                source=i.source,
                fixture=i.fixture,
                device_count=len(i.group.device_ids),
                risk=i.group.risk,
            )
            for i in incidents.values()
        ]

    @app.get("/api/incidents/{incident_id}")
    async def get_incident(incident_id: str) -> Incident:
        return find_incident(incident_id)

    @app.post("/api/analyses", status_code=202)
    async def start_analysis(request: AnalysisRequest) -> AnalysisCreated:
        incident = find_incident(request.incident_id)
        try:
            incident = with_injection(incident, request.injection)
        except ValueError as error:
            raise ApiError(422, "invalid_request", str(error)) from None
        if any(not run.finished for run in runs.values()):
            raise ApiError(409, "busy", "Another analysis is running. Wait for it to finish.")
        while len(runs) >= MAX_ANALYSES:
            del runs[next(iter(runs))]
        analysis_id = uuid.uuid4().hex[:12]
        analysis = Analysis(
            id=analysis_id,
            incident_id=request.incident_id,
            injection=request.injection,
            status="running",
            argus=None,
            naive=None,
            errors=[],
        )
        run = Run(analysis, incident, request.compare)
        runs[analysis_id] = run
        run.task = asyncio.create_task(run_analysis(run, provider))
        return AnalysisCreated(analysis_id=analysis_id)

    @app.get("/api/analyses/{analysis_id}")
    async def get_analysis(analysis_id: str) -> Analysis:
        return find_run(analysis_id).analysis

    @app.get("/api/analyses/{analysis_id}/events")
    async def stream(analysis_id: str, request: Request) -> Response:
        run = find_run(analysis_id)
        last = request.headers.get("last-event-id", "")
        after = int(last) if re.fullmatch(r"[0-9]{1,9}", last) else 0
        if run.finished and after >= len(run.events):
            return Response(status_code=204)  # tells EventSource to stop reconnecting
        return StreamingResponse(
            sse(run, after), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.post("/api/analyses/{analysis_id}/decision")
    async def post_decision(analysis_id: str, request: DecisionRequest) -> Containment:
        return decide(find_run(analysis_id), request)

    @app.get("/api/analyses/{analysis_id}/voice-context")
    async def get_voice_context(analysis_id: str) -> VoiceContext:
        return voice_context(find_run(analysis_id))

    @app.get("/api/evaluation")
    def evaluation() -> EvaluationReport:
        return EvaluationReport(
            detection=load_report("detection.json", DetectionReport),
            manipulation=load_report("manipulation.json", ManipulationReport),
        )

    @app.post("/api/voice/session")
    async def start_voice(request: VoiceSessionRequest) -> Response:
        status = voice_status(settings)
        if not status.configured:
            raise ApiError(503, "voice_not_configured", status.reason)
        voice_context(find_run(request.analysis_id))  # refuses until ARGUS is done
        try:
            async with httpx.AsyncClient(timeout=15) as http:
                reply = await http.post(
                    VOQALIZE_URL,
                    headers={"Authorization": f"Bearer {settings.voqalize_secret_key}"},
                    json={
                        "agent_id": settings.voqalize_agent_id,
                        "init": {"analysis_id": request.analysis_id},
                        "config": {"record": False},
                    },
                )
        except httpx.HTTPError:
            raise ApiError(502, "voice_unreachable", "Voqalize could not be reached.") from None
        return Response(reply.content, status_code=reply.status_code, media_type="application/json")

    if DIST_DIR.is_dir():
        app.mount("/", StaticFiles(directory=DIST_DIR, html=True))
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    uvicorn.run(create_app(), host="127.0.0.1", port=8000, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
