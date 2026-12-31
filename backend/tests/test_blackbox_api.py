"""The HTTP API. No model, no network and no real port."""

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from blackbox import api
from blackbox.runtime import Runtime
from blackbox.settings import Settings

PORT = 8123
ORIGIN = {"Origin": "http://127.0.0.1:5173"}
SECRET = "sk_test_never_in_the_browser"
VOICE = {
    "voqalize_agent_id": "agent-1",
    "voqalize_secret_key": SECRET,
    "voqalize_cortex_url": "wss://cortex.test",
}


@pytest.fixture
def make(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "DIST_DIR", tmp_path / "dist")

    def build(runtime: Runtime | None = None, **settings) -> TestClient:
        chosen = Settings(blackbox_provider="offline", blackbox_port=PORT, **settings)
        # Without "with", the background task does not run: the tests move the clock themselves.
        app = api.create_app(chosen, runtime)
        return TestClient(app, base_url=f"http://127.0.0.1:{PORT}", headers=ORIGIN)

    return build


def refused(reply: httpx.Response) -> tuple[int, str]:
    body = reply.json()
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}
    return reply.status_code, body["error"]["code"]


def test_health_says_that_no_ai_runs(make) -> None:
    assert make().get("/api/health").json() == {
        "status": "ok",
        "ai": {"ai": False, "model": None, "label": "NO AI: fixed answers only"},
        "voice": {"configured": False, "reason": "not configured: VOQALIZE_AGENT_ID is empty"},
    }


def test_system_describes_everything_in_plain_words(make) -> None:
    system = make().get("/api/system").json()
    assert set(system) == {"services", "edges", "faults", "scenarios"}
    plain = {service["name"]: service["plain"] for service in system["services"]}
    assert plain["payments"] == "Payments: takes the money"
    for edge in system["edges"]:
        assert set(edge) == {"source", "target", "critical"}
        assert edge["source"] in {*plain, "users"} and edge["target"] in plain
    for fault in system["faults"]:
        assert set(fault) == {"kind", "label", "plain", "targets", "default_magnitude", "unit"}
    assert [scenario["id"] for scenario in system["scenarios"]] == ["retry_storm"]


def test_state_has_the_agreed_form(make) -> None:
    runtime = Runtime()
    runtime.advance(5)
    state = make(runtime).get("/api/state").json()
    assert set(state) == {
        "version", "run_id", "phase", "running", "speed", "t_s", "users", "services", "edges",
        "active_faults", "events", "history", "headline", "served_normally",
        "discovery", "case",
    }  # fmt: skip
    assert state["case"] is None and state["discovery"] is None
    assert set(state["users"]) == {"ok_rps", "failed_rps", "failed_rate", "latency_ms"}
    assert set(state["services"][0]) == {
        "name", "status", "latency_ms", "error_rate", "in_flight", "capacity", "queue",
        "queue_limit",
    }  # fmt: skip
    pools = {(e["source"], e["target"]): e["pool_size"] for e in state["edges"]}
    assert pools["orders", "postgres"] == 80 and pools["orders", "payments"] is None
    assert all(edge["breaker"] is None for edge in state["edges"])
    assert set(state["history"]) == {"t_s", "ok_rps", "failed_rps", "latency_ms"}


def test_break_wait_reset(make) -> None:
    runtime = Runtime()
    client = make(runtime)
    reply = client.post("/api/break", json={"scenario": "retry_storm"})
    assert reply.status_code == 200 and reply.json()["phase"] == "faults_active"
    again = client.post("/api/break", json={"scenario": "retry_storm"})
    assert refused(again) == (409, "faults_active")
    assert client.get("/api/state").json() == reply.json()

    runtime.advance(80)
    assert client.get("/api/state").json()["phase"] == "faults_cleared"
    assert client.post("/api/control", json={"action": "pause"}).json()["running"] is False
    state = client.post("/api/control", json={"action": "reset"}).json()
    assert state["phase"] == "healthy" and state["running"] is True


def test_single_faults_can_be_chosen(make) -> None:
    fault = {"kind": "crash", "target": "payments", "magnitude": 1, "duration_s": 20}
    [active] = make().post("/api/break", json={"faults": [fault]}).json()["active_faults"]
    assert active == {"kind": "crash", "target": "payments", "magnitude": 1, "ends_in_s": 20}


GOOD = {"kind": "latency", "target": "redis", "magnitude": 100, "duration_s": 20}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"scenario": "other"},
        {"scenario": "retry_storm", "faults": [GOOD]},
        {"faults": []},
        {"faults": [GOOD] * 6},
        {"faults": [GOOD | {"target": "<script>"}]},
        {"faults": [GOOD | {"kind": "deploy"}]},
        {"faults": [GOOD | {"magnitude": -1}]},
        {"faults": [GOOD | {"magnitude": "NaN"}]},
        {"faults": [GOOD | {"duration_s": 0}]},
        {"faults": [GOOD | {"duration_s": 1e9}]},
        {"faults": [GOOD | {"extra": 1}]},
    ],
)
def test_bad_breaks_are_refused_without_an_effect(make, body) -> None:
    client = make()
    reply = client.post("/api/break", json=body)
    assert refused(reply) == (422, "invalid_request")
    assert "<script>" not in reply.text
    assert client.get("/api/state").json()["phase"] == "healthy"


def test_a_search_is_started_watched_and_stopped(make) -> None:
    def discover(client: TestClient, action: str, **headers: str) -> httpx.Response:
        return client.post("/api/discover", json={"action": action}, headers=headers)

    with make() as client:  # one event loop for the search and all requests
        for origin in ("http://evil.test", "null"):
            assert refused(discover(client, "start", Origin=origin)) == (403, "forbidden_origin")
        assert refused(discover(client, "explode")) == (422, "invalid_request")
        assert client.get("/api/state").json()["discovery"] is None
        assert discover(client, "stop").json()["discovery"] is None

        first = discover(client, "start").json()["discovery"]
        assert set(first) == {
            "id", "status", "tested", "total", "problems", "left_out", "text", "also_known",
            "result",
        }  # fmt: skip
        assert (first["status"], first["total"], first["result"]) == ("searching", None, None)
        assert discover(client, "start").json()["discovery"]["id"] == first["id"]
        end = time.monotonic() + 30
        while client.get("/api/state").json()["discovery"]["tested"] == 0:
            assert time.monotonic() < end, "nothing is tested"
            time.sleep(0.02)
        assert discover(client, "stop").json()["discovery"]["status"] == "stopped"

        client.post("/api/break", json={"scenario": "retry_storm"})
        assert refused(discover(client, "start")) == (409, "shop_busy")


def test_other_errors_have_the_same_form(make) -> None:
    client = make()
    assert refused(client.post("/api/control", json={"action": "explode"}))[0] == 422
    assert refused(client.get("/api/nothing")) == (404, "not_found")


def test_only_local_pages_may_give_commands(make) -> None:
    client = make()
    body = {"scenario": "retry_storm"}
    for origin in ("http://evil.test", "http://127.0.0.1:8000", "null", ""):
        reply = client.post("/api/break", json=body, headers={"Origin": origin})
        assert refused(reply) == (403, "forbidden_origin")
    assert refused(client.get("/api/state", headers={"Host": "evil.test"}))[0] == 403
    text = client.post(
        "/api/break", content=json.dumps(body), headers={"Content-Type": "text/plain"}
    )
    assert refused(text) == (422, "invalid_request")
    assert client.get("/api/state").json()["phase"] == "healthy"
    own = client.post("/api/break", json=body, headers={"Origin": f"http://localhost:{PORT}"})
    assert own.status_code == 200
    assert own.headers["x-content-type-options"] == "nosniff"


def test_the_stream_sends_the_state_and_then_every_change() -> None:
    async def scenario() -> list[dict]:
        runtime = Runtime()
        messages = api.sse(runtime)
        seen = [await anext(messages)]
        runtime.break_shop()
        seen.append(await anext(messages))
        runtime.advance(1)
        runtime.advance(1)  # a slow client gets the newest state, not every one
        seen.append(await anext(messages))
        waiting = asyncio.create_task(anext(messages))
        await asyncio.sleep(0.05)
        assert not waiting.done()  # nothing changed, so nothing is sent
        runtime.control("pause")
        seen.append(await waiting)
        await messages.aclose()
        return [json.loads(message.removeprefix("data: ")) for message in seen]

    first, broken, later, paused = asyncio.run(scenario())
    assert first["phase"] == "healthy" and broken["phase"] == "faults_active"
    assert later["t_s"] == 2 and later["version"] == broken["version"] + 2
    assert paused["running"] is False


def test_an_idle_stream_is_kept_open(monkeypatch) -> None:
    monkeypatch.setattr(api, "PING_S", 0.01)

    async def scenario() -> str:
        messages = api.sse(Runtime())
        await anext(messages)
        return await anext(messages)

    assert asyncio.run(scenario()) == ": ping\n\n"


def fake_voqalize(monkeypatch, handler) -> None:
    real = httpx.AsyncClient
    monkeypatch.setattr(
        api.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )


def test_voice_session_keeps_the_secret_on_the_server(make, monkeypatch) -> None:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"token": "short-lived"})

    client = make(**VOICE)
    fake_voqalize(monkeypatch, answer)
    reply = client.post("/api/voice/session", json={})
    assert reply.json() == {"token": "short-lived"} and SECRET not in reply.text
    [request] = sent
    assert request.headers["authorization"] == f"Bearer {SECRET}"
    assert json.loads(request.content) == {
        "agent_id": "agent-1",
        "init": {},
        "config": {"record": False},
    }
    assert SECRET not in client.get("/api/health").text
    assert refused(client.post("/api/voice/session", json={"record": True}))[0] == 422


def test_voice_problems_are_named(make, monkeypatch) -> None:
    assert refused(make().post("/api/voice/session", json={})) == (503, "voice_not_configured")

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"no route with {SECRET}")

    client = make(**VOICE)
    fake_voqalize(monkeypatch, down)
    reply = client.post("/api/voice/session", json={})
    assert refused(reply) == (502, "voice_unreachable") and SECRET not in reply.text


def test_the_background_task_runs_while_the_server_does(make) -> None:
    with make(Runtime(speed=50)) as client:
        end = time.monotonic() + 5
        while client.get("/api/state").json()["t_s"] == 0:
            assert time.monotonic() < end, "the shop does not move"
            time.sleep(0.02)
