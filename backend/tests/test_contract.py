"""The TypeScript types, the UI fixture and the Pydantic models must agree."""

import json
import re
from pathlib import Path
from types import NoneType, UnionType
from typing import Any, Literal, Union, get_args, get_origin

from pydantic import TypeAdapter

from argus import schemas

ROOT = Path(__file__).resolve().parents[2]
TS = (ROOT / "frontend/src/types.ts").read_text()
FIXTURE = json.loads((ROOT / "frontend/src/fixtures/incident.json").read_text())
NAMED = {
    getattr(schemas, n): n
    for n in ("Provenance", "Verdict", "Mode", "TextField", "ClaimType", "ClaimStatus")
} | {schemas.RejectCode: "RejectCode"}


def ts_type(t: Any) -> str:
    """Render a Python annotation the way types.ts writes it."""
    if t in NAMED:
        return NAMED[t]
    if t is NoneType:
        return "null"
    if t is str:
        return "string"
    if t is bool:
        return "boolean"
    if t in (int, float):
        return "number"
    origin, args = get_origin(t), get_args(t)
    if origin is Literal:
        return " | ".join(json.dumps(a) for a in args)
    if origin in (Union, UnionType):
        return " | ".join(ts_type(a) for a in args)
    if origin is list:
        return f"{ts_type(args[0])}[]"
    if origin is dict:
        return f"Record<{ts_type(args[0])}, {ts_type(args[1])}>"
    return t.__name__


def python_models() -> dict[str, dict[str, str]]:
    return {
        name: {f: ts_type(info.annotation) for f, info in cls.model_fields.items()}
        for name, cls in vars(schemas).items()
        if isinstance(cls, type) and issubclass(cls, schemas.Model) and cls is not schemas.Model
    }


def test_types_ts_matches_schemas() -> None:
    interfaces = {
        name: dict(re.findall(r"^  (\w+): (.+);$", body, re.M))
        for name, body in re.findall(r"export interface (\w+) \{\n(.*?)\n\}", TS, re.S)
    }
    assert interfaces == python_models()


def test_named_literals_match() -> None:
    for alias, name in NAMED.items():
        match = re.search(rf"export type {name} =(.*?);", TS, re.S)
        assert match, name
        assert set(re.findall(r'"(\w+)"', match[1])) == set(get_args(alias)), name


def test_fixture_is_valid_and_marked() -> None:
    assert "FIXTURE" in FIXTURE["_fixture"]
    incident = schemas.Incident.model_validate(FIXTURE["incident"])
    assert incident.fixture and "FIXTURE" in incident.title
    schemas.Analysis.model_validate(FIXTURE["analysis"])
    schemas.Health.model_validate(FIXTURE["health"])
    schemas.EvaluationReport.model_validate(FIXTURE["evaluation"])
    TypeAdapter(list[schemas.StreamEvent]).validate_python(FIXTURE["stream"])
