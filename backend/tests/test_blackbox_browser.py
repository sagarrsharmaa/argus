"""The shop as a browser tab runs it. In a process of its own: browser.py replaces modules and two
asyncio functions, which must never reach the tests of the server."""

import json
import subprocess
import sys

import pytest

START = """
import asyncio, json, sys
from blackbox import browser

async def main():
    states, ended = [], []
    shop = browser.start(states.append, lambda: ended.append(True))
    async def until(reached):
        for _ in range(2000):  # half a second of shop time each, however slow this computer is
            if reached():
                return
            shop.advance(0.5)
            await asyncio.sleep(0.001)
        raise TimeoutError
    def ask(name, body=None, proposal=""):
        reply = json.loads(shop.answer(name, json.dumps(body or {}), proposal))
        assert set(reply) == {"status", "body"}
        return reply["status"], reply["body"]
    def refused(*request):
        status, body = ask(*request)
        return [status, body["error"]["code"]]
    def case():
        return json.loads(states[-1])["case"] or {"status": None, "proposal": None}
    def offer():
        return case()["status"] == "awaiting_approval" and case()["proposal"]["status"] == "pending"
    def seen(proposal):
        return {"run_id": proposal["run_id"], "revision": proposal["revision"]}
"""
END = """
asyncio.run(main())
"""


def run(body: str) -> dict:
    """What `body`, the rest of main(), prints as JSON."""
    lines = "".join(f"    {line}\n" for line in body.strip().splitlines())
    done = subprocess.run(
        [sys.executable, "-c", START + lines + END],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_whole_story() -> None:
    told = run("""
broke = ask("break", {"scenario": "retry_storm"})
again = refused("break", {"scenario": "retry_storm"})
await until(offer)
steps = [len(json.loads(state)["case"]["steps"]) for state in states if json.loads(state)["case"]]
proposal = case()["proposal"]
wrong = refused("approve", seen(proposal) | {"revision": proposal["revision"] + 1}, proposal["id"])
other = refused("approve", seen(proposal), "P-99")
untouched = case()["proposal"]["status"]
approved = ask("approve", seen(proposal), proposal["id"])
await until(lambda: case()["status"] == "recovered")
versions = [json.loads(state)["version"] for state in states]
print(json.dumps({
    "broke": broke, "again": again, "steps": sorted(set(steps)), "wrong": wrong, "other": other,
    "untouched": untouched, "approved": approved, "ended": ended,
    "in order": versions == sorted(set(versions)), "by": case()["explanation_by"],
}))
""")
    steps = told.pop("steps")
    assert steps == list(range(len(steps))) and len(steps) > 5  # each one was shown by itself
    assert told == {
        "broke": [200, {}],
        "again": [409, "faults_active"],
        "wrong": [409, "stale_proposal"],
        "other": [409, "stale_proposal"],
        "untouched": "pending",
        "approved": [200, {}],
        "ended": [],
        "in order": True,
        "by": "rules",
    }


def test_asking_during_the_problems_waits_for_their_end() -> None:
    told = run("""
state = lambda: json.loads(states[-1])
ask("break", {"scenario": "retry_storm"})
await until(lambda: ask("investigate")[0] == 200)
asked = {"left": bool(state()["active_faults"]), "case": state()["case"],
    "told": [event["kind"] for event in state()["events"]].count("wait")}
ask("investigate")
again = [event["kind"] for event in state()["events"]].count("wait")
await until(lambda: state()["case"])
began = state()["active_faults"]
await until(offer)
first = case()["proposal"]
approved = ask("approve", seen(first), first["id"])[0]
await until(lambda: case()["status"] == "recovered")
print(json.dumps({"asked": asked, "again": again, "began": began, "first": first["id"],
    "approved": approved, "applied": case()["proposal"]["id"]}))
""")
    assert told == {
        "asked": {"left": True, "case": None, "told": 1},
        "again": 1,
        "began": [],
        "first": "P-1",
        "approved": 200,
        "applied": "P-1",
    }


def test_without_an_ai_the_second_opinion_changes_nothing() -> None:
    told = run("""
from blackbox import casework
asked = []
real = casework.investigator.second_opinion
async def watched(case, telemetry, get_lab, provider):
    new = await real(case, telemetry, get_lab, provider)
    asked.append([provider is None, new is case])
    return new
import dataclasses
detective = dataclasses.replace(shop._detective, second_opinion=watched)
shop._detective = shop._casework._detective = detective
ask("break", {"scenario": "retry_storm"})
await until(offer)
first = case()
await until(lambda: asked)
await asyncio.sleep(0.05)
same = [json.loads(state)["case"] == first for state in states[-3:]]
print(json.dumps({"asked": asked, "same": same[-1], "ai": case()["ai"]["ai"],
    "approved": ask("approve", seen(first["proposal"]), first["proposal"]["id"])[0]}))
""")
    assert told == {"asked": [[True, True]], "same": True, "ai": False, "approved": 200}


def test_an_offer_that_ran_out_is_tested_again() -> None:
    told = run("""
ask("break", {"scenario": "retry_storm"})
await until(offer)
old = case()["proposal"]
await until(lambda: offer() and case()["proposal"]["id"] != old["id"])
print(json.dumps({"old": refused("approve", seen(old), old["id"])}))
""")
    assert told == {"old": [409, "stale_proposal"]}


def test_an_offer_is_not_tested_again_in_a_hidden_tab() -> None:
    told = run("""
ask("break", {"scenario": "retry_storm"})
await until(offer)
old = case()["proposal"]["id"]
ask("hidden")
await until(lambda: case()["proposal"]["status"] == "expired")
later = json.loads(states[-1])["t_s"] + 10
await until(lambda: json.loads(states[-1])["t_s"] > later)
kept = case()["proposal"]
ask("shown")
await until(lambda: offer() and case()["proposal"]["id"] != old)
print(json.dumps([kept["id"] == old, kept["status"]]))
""")
    assert told == [True, "expired"]


def test_requests_are_answered_as_the_server_does() -> None:
    told = run("""
health, system = ask("health"), ask("system")
bad = json.loads(shop.answer("control", '{"action": "<script>"}'))
print(json.dumps({
    "health": health, "system": sorted(system[1]), "bad": bad,
    "no json": json.loads(shop.answer("break", "{"))["status"],
    "strength": refused("break", {"faults": [
        {"kind": "crash", "target": "nowhere", "magnitude": 1, "duration_s": 20}]}),
    "decision": refused("approve", {"run_id": "x"}, "P-1"),
    "no incident": refused("investigate"),
    "discover": refused("discover", {"action": "start"}),
    "unknown": refused("voice"),
    "discovery": json.loads(states[-1])["discovery"],
}))
""")
    assert told["health"][1]["ai"]["ai"] is False
    assert told["health"][1]["voice"]["configured"] is False
    assert told["system"] == ["edges", "faults", "scenarios", "services"]
    assert told["bad"]["status"] == 422 and "<script>" not in json.dumps(told["bad"])
    assert told["no json"] == 422
    assert told["strength"] == told["decision"] == [422, "invalid_request"]
    assert told["no incident"] == [409, "no_incident"]
    assert told["discover"] == [409, "not_available"]
    assert told["unknown"] == [404, "not_found"]
    assert told["discovery"] is None


def test_reset_gives_a_fresh_shop() -> None:
    told = run("""
before = json.loads(states[-1])["run_id"]
ask("break", {"scenario": "retry_storm"})
broken = json.loads(states[-1])["phase"]
reply = ask("control", {"action": "reset"})
now = json.loads(states[-1])
print(json.dumps([broken, reply, now["phase"], now["run_id"] != before, now["case"]]))
""")
    assert told == ["faults_active", [200, {}], "healthy", True, None]


def test_a_crash_is_told_without_its_details() -> None:
    told = run("""
def crash(**_):
    raise RuntimeError("private detail")
shop.investigate = crash
reply = ask("investigate")
shop._publish = crash
while not ended:  # the shop goes on by itself, and that is where it crashes now
    await asyncio.sleep(0.01)
print(json.dumps([reply, ended]))
""")
    error = {"code": "internal_error", "message": "Something failed. Start over to go on."}
    assert told == [[500, {"error": error}], [True]]


@pytest.mark.parametrize("name", ["anthropic", "dotenv"])
def test_works_without_the_packages_that_a_tab_does_not_have(name) -> None:
    told = run(f"""
print(json.dumps([
    hasattr(sys.modules["{name}"], "__file__"),
    sorted(set(sys.modules) & {{
        "fastapi", "httpx", "uvicorn", "certifi", "multiprocessing", "blackbox.api",
        "blackbox.voice", "blackbox.speech", "blackbox.commands", "blackbox.eval_blind",
        "blackbox.experiments", "blackbox.reference",
    }}),
    hasattr(sys.modules["blackbox.discover"], "__file__"),
]))
""")
    assert told == [False, [], False]
