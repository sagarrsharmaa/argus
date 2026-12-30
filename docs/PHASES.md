# Phases

Each phase ends with a test someone else can run. Phases 1, 2 and 3 run at the same time. Commands run from the repository root.

```mermaid
flowchart LR
  P0[0 Skeleton] --> P1[1 Detection: A]
  P0 --> P2[2 Investigation and API: B]
  P0 --> P3[3 Dashboard: C]
  P1 --> P4[4 Integration]
  P2 --> P4
  P3 --> P4
  P4 --> P5[5 Evaluation]
  P5 --> P6[6 Docs and rehearsal]
  P6 -.-> P7[7 Later]
```

## Phase 0: skeleton

**Goal:** three builders can start without talking.

**Deliverables:** architecture, contracts, Python dependencies, schemas, TypeScript types, fixture.

**Exit test:**
- `uv sync` succeeds.
- `uv run pytest backend/tests/test_contract.py` passes.

## Phase 1: detection (A)

**Goal:** find coordinated groups and compare fairly with a per-device baseline.

**Deliverables:** flow loader, similarity graph, groups with reasons, Isolation Forest, two incident files, detection evaluation.

**Exit test:**
- `uv run python -m argus.incidents` writes `campus-52` and `office-update`. Both load as `Incident`, and a test finds no label text in them.
- `uv run python -m argus.eval_detection --split tune` writes tune results, and a second run gives the same counts.
- A test proves that only `eval_detection.py` imports the ground truth.
- After `--freeze`, changing the config makes the held-out run refuse.
- The held-out run happens once, after both files reach their expected size. If they have not, its state is "not measured", not a guess.

## Phase 2: investigation and API (B)

**Goal:** an AI explanation in which every accepted claim is checked by code.

**Deliverables:** providers with cache, tools, both agents, verifier, containment, API with streaming, voice server, manipulation cases.

**Exit test:**
- Verifier tests cover a pass and a fail for every claim type and every reject code.
- A test shows that no combination of claims citing only `T` records gives `cleared`.
- A test shows that a guard finding the model missed gives `needs_review`, never `cleared`.
- API tests cover every route, every error code, SSE replay and a rejected foreign `Origin`.
- With no provider, results are labelled "NO AI".
- With empty voice variables, `/api/voice/session` returns 503 and `python -m argus.voice` exits with a clear message.
- A test shows that the voice module has no way to send a decision.

## Phase 3: dashboard (C)

**Goal:** one screen that tells the story without explanation.

**Deliverables:** graph with device and group views, timeline, evidence with provenance, claims including rejected ones, approval, attack box, side-by-side result, evaluation panel, voice control.

**Exit test:**
- `pnpm typecheck`, `pnpm test` and `pnpm build` pass in `frontend/`.
- `?fixture=1` shows every panel and the fixture banner.
- With the API stopped and no `fixture` parameter, an error appears and no fixture data does.
- Typing `<img src=x onerror=alert(1)>` as device text shows those characters and runs nothing.
- Everything fits a 1440 by 900 window, works by keyboard, and has no console errors.

## Phase 4: integration

**Goal:** the three parts work together on real incidents.

**Deliverables:** fixes in each owner's files.

**Exit test:**
- All Python and frontend checks pass together.
- In a browser, `campus-52` runs from graph to verdict to simulated approval with a real model.
- `office-update` finishes. If it is not cleared, that is recorded, not hidden.
- An attack typed by hand runs through both agents.
- `git status` shows no raw data, cache or `.env`.

## Phase 5: evaluation

**Goal:** honest numbers from one command.

**Deliverables:** `reports/detection.json`, `reports/manipulation.json`.

**Exit test:**
- `uv run python -m argus.eval_all` runs through, and a second run uses the cache.
- Every number in the UI and docs can be found in a report file.
- Failed runs are listed, not dropped.
- Counts are given for naive, ARGUS model only, and ARGUS, with *degraded* beside *fooled*.

**Status:** measured on 30 December 2026, with the held-out captures run once. The numbers and their limits are in the [README](../README.md#results).

## Phase 6: docs and rehearsal

**Goal:** anyone can run it and present it.

**Deliverables:** `README.md`, `docs/DEMO.md` with script, pitch and likely judge questions.

**Exit test:**
- A clean copy starts by following only the README.
- The docs cite the dataset, mark synthetic parts, state the limits, and say that voice has not been tested live.
- The demo has been timed once with a real model and once with cached replies.

## Phase 7: later, not part of this build

- Live voice test, once Voqalize credentials exist.
- Graph neural network, if enough labelled networks are available for a fair test.
- Live flow input, login and roles, lasting storage, and evaluation on a different network.
