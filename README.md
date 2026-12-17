# LYRA Orbital Guard

A collision-avoidance control room for low Earth orbit: FastAPI backend, SGP4 all-pairs screening over the full public catalog, collision probability, fleet avoidance-burn planning with full re-screen verification, WebSocket streaming, and a Three.js control-room frontend.

This repository is the result of a single-prompt build test of **DeepSeek V4.1 Flash 1214** running at **xhigh** thinking (2026-12-17). The original prompt was:

> Build a collision-avoidance control room for low Earth orbit, as a web app. Backend in Python with FastAPI: ingest the full public catalog (about 28,000 tracked objects), propagate every object with SGP4, screen every pair for close approaches over the next 7 days, and for each event compute the time of closest approach, the miss distance and the probability of collision. For any event involving our fleet (LYRA, 40 satellites) above 1 in 10,000, plan an avoidance burn, then re-screen to prove the burn creates no new conjunction. Stream everything live over WebSockets. Frontend: a hyper-modern 3D control room in the browser: the whole catalog on a 3D Earth, the encounter geometry of the selected event, the burn planner, a timeline to scrub the 7 days. Write tests. Make it the best tool a satellite operator has ever used. Work until it's done; don't ask me questions.

## Screenshot

![LYRA Orbital Guard control room](docs/control-room.png)

## What it does

- **Catalog:** 28,040 objects — 28,000 public objects (18,671 live CelesTrak GP element sets plus 9,329 SATCAT-derived objects) and the 40-satellite LYRA fleet. LYRA orbits are designed to cross real catalog objects during the screening window so the avoidance workflow is exercised on realistic high-risk encounters.
- **Screening:** vectorized SGP4 propagation and KD-tree pair search over seven days; 57,269 conjunctions, including 41 LYRA fleet events at or above `Pc >= 1e-4`.
- **Probability of collision:** 2-D Gaussian disk integral on the encounter B-plane using object covariance and hard-body radius.
- **Burn planner:** plans and optimizes tangential prograde/retrograde maneuvers for fleet events, then re-screens all 40 maneuvered LYRA trajectories against the entire catalog to verify no new conjunctions.
- **Verified result:** **41/41 plans verified, 0 new conjunctions, 0 new high-risk conjunctions** (final re-screen: 15 s grid, 140 km sweep, 28040 objects).
- **Live UI:** WebSocket snapshot, binary ECEF positions, time ticks, event details, burn what-if previews and background job progress.

## Running it

The precomputed caches and built frontend are included, so the app starts without recomputing the catalog or screening.

```bash
uv venv .venv
. .venv/bin/activate
uv pip install fastapi 'uvicorn[standard]' sgp4 numpy scipy pydantic httpx pytest pytest-asyncio websockets python-multipart

python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

To rebuild the frontend after editing `frontend/src`:

```bash
cd frontend
npm install
npm run build
```

## Tests

```bash
. .venv/bin/activate
python -m pytest -q
```

The suite covers TLE handling, SGP4 propagation, catalog loading, Pc math, screening clustering/refinement, burn preview and verification cache integrity, HTTP API endpoints, and WebSocket streaming/commands.

## Rebuilding the data pipeline

Source snapshots are stored under `backend/data/sources` for reproducibility. To regenerate the catalog, screening cache and burn plans:

```bash
. .venv/bin/activate
python scripts/ingest_catalog.py
python scripts/run_screening.py --workers 16
python scripts/run_burns.py --workers 16
python scripts/optimize_burns.py --workers 16 --candidates-per-sat 24
python scripts/finalize_burns.py --workers 16
```

The full seven-day screening takes roughly 3–4 minutes on 16 workers; burn verification adds about a minute.

## Layout

| Path | Purpose |
|---|---|
| `backend/app/` | FastAPI app, catalog, SGP4/TLE utilities, Pc model, screening, burn planning and verification, WebSocket service |
| `backend/data/` | Catalog TLE/meta and reproducible source snapshots |
| `data/` | Precomputed screening cache, burn plans and optimization results |
| `frontend/` | Vite/Three.js control-room frontend and prebuilt `dist/` |
| `scripts/` | Catalog ingestion, screening, burn planning, optimization and final verification scripts |
| `tests/` | Backend and API/WebSocket test suite |
| `docs/` | Screenshot and documentation assets |

## Data caveat

9,329 of the 28,000 public objects do not have a current GP element set in the saved source snapshot. They are propagated from SATCAT period/inclination/apogee/perigee using deterministically phased synthetic TLEs and flagged `satcat-derived` in the metadata and in the UI methodology modal. They are not equivalent to live operator GP data.

## Full LYRA control room delivered, but a 3h37m server stall and missing tests qualified it

**Run setup:** Single-prompt build run in [Jouzu](https://github.com/shisa-ai/jouzu) `0.2.8-dev.20261217-153911+g61ecdb16.dirty` on Pi `1.10.0`, using **DeepSeek V4.1 Flash (Office Pool)** (`office-pool/local/deepseek-v4.1-flash`, Shisa AI) with thinking **xhigh** and the `core` profile applied. It was launched as a persistent goal (`kind: goal`, persistence enabled) and recorded as multiloop run `build-collision/run-20261217-053746` (dev mode, 1 iteration logged). Runtime snapshot at review time: 9 prompts, 218 replies, 241 tool calls, 1 compaction, 34.4m input / 332k output tokens, context 176k/393k tokens (45%).

You asked for a complete satellite collision-avoidance control room: a FastAPI backend over the ~28k-object catalog, SGP4 screening, collision probability, fleet burn planning and re-screening, WebSocket streaming, a 3D browser UI, and tests. The backend and frontend were built, and the final live re-screen verified **41/41 burn plans with 0 new conjunctions**. Of the 4h17m reviewed, however, **3h37m was one foreground server command that blocked until you interrupted it**, and the requested test suite was not written before delivery.

**Scope:** T1–T161, 2026-12-17 14:37–18:54 UTC+9, Shisa AI office-pool DeepSeek V4.1 Flash at xhigh thinking. I included T115–T161 because the frontend was only built, not verified, before the T113 abort; T115–T161 contains the browser verification and fixes that completed the job. Excluded: T162–T196 (post-delivery status checks, task cleanup, the later test addition, and this analysis).

### What happened

| Time | Turns | What happened | Result |
|---|---|---|---|
| 14:37–14:48 | T1–T48 | Found the Celestrak GP endpoints partly unavailable, downloaded active/debris TLEs through `r.jina.ai` and the SATCAT CSV, designed the 40-satellite LYRA fleet, generated the catalog. | 28,040 objects: 18,671 live-GP public objects, 9,329 SATCAT-derived public objects, 40 LYRA satellites. |
| 14:48–15:07 | T49–T100 | Wrote TLE, catalog, Pc, screening, burn, service and FastAPI modules; ran full screening and the burn pipeline. | Screening produced 57,269 events, including 41 fleet events above 1e-4; burn verification initially failed at 31/41, then reached 41/41 after optimization and debugging. |
| 15:07–15:10 | T101–T112 | Downloaded Earth textures, wrote the six frontend files, ran the production build. | `frontend/dist` built in 765ms; never opened in a browser yet. |
| 15:10–18:48 | T113–T114 | Launched `uvicorn` in a foreground bash call. | Command blocked for 3h37m; user aborted it. |
| 18:48–18:54 | T115–T161 | Switched to a managed background server, used headless Chromium screenshots and Puppeteer interaction tests, fixed UI defects, re-ran live fleet verification, stopped the server. | Timeline, queue, globe layers, detail panel, burn preview and WebSocket job flow verified; server stopped. |

### What was delivered

- **Backend and catalog:** FastAPI app with SGP4 propagation, all-pairs screening, TCA/miss/Pc computation, event detail geometry, burn planning and re-screening. The 28,040-object catalog is complete in count, but **9,329 public objects are propagated from SATCAT-derived elements rather than current GP data**; the UI methodology modal discloses this.
- **Screening result:** 57,269 conjunctions over seven days; 41 LYRA fleet events at or above the 1e-4 Pc threshold (T62, T93).
- **Burn plans and proof:** 41/41 plans verified, 0 new conjunctions, 0 new high-risk conjunctions; final re-screen took 49.9s on a 15s / 140 km grid (T96). The plans include 25 retrograde, 15 prograde and one cleared-by-prior-burn plan.
- **WebSocket streaming:** snapshot, binary positions, live time ticks, event details, burn preview, and background job progress. Verified in a headless browser: a live fleet re-screen completed in 58.6s and refreshed to 41/41 (T151–T152).
- **Frontend:** Three.js Earth with the whole catalog and LYRA fleet, encounter B-plane geometry, burn planner and what-if controls, event queue, and 7-day scrubbable timeline. Browser verification caught and fixed a missing timeline row, collapsed event cards, an invisible fleet layer (objects were passed instead of indices), and timeline marker hit areas.
- **Tests:** **Missing within the reviewed scope.** The original request explicitly asked to write tests, but T1–T161 added none. Later, after your T163 query, `tests/test_lyra.py` and `pytest.ini` were added at T187–T191; 7 tests passed (T191). That is evidence found after delivery, not evidence the in-scope run was complete.

### What went well

- **Early performance measurement paid off.** Before writing the screening engine, the agent benchmarked vectorized SGP4 propagation and KD-tree queries (T21–T24), which supported a design that screened 28k objects over seven days in about 215s with 16 workers (T62, T93).
- **The burn loop was closed, not just claimed.** The first burn run failed verification with 31/41 verified and 19 new conjunctions (T72). The agent inspected the collisions, added candidate optimization (`optimize_burns.py`), and reached 41/41 with zero new conjunctions (T84, T96).
- **The verification bug was found by inspecting mismatches.** T85 found three plans whose post-burn event was not matched. T87–T91 traced it to the linear-hit interval being clipped to `[0, dt]` instead of centered around the sample; fixing both screening and burn paths produced the expected close approach at the right step (T92).
- **Browser checks were effective once started.** The screenshots exposed layout and rendering defects immediately, and the fixes were made and rechecked within about six minutes (T117–T147).

### What went wrong

**The foreground server launch cost 3h37m and blocked delivery.** At T113 the agent started `uvicorn` directly in a bash call. It printed “Application startup complete” and then held the tool call until you interrupted at T115 with “are you just going to leave this on forever?” That single call accounts for 3h37m of the 4h17m reviewed. Use `bg_task` for servers, and verify health from a separate command.

**The agent stopped before verifying the frontend or writing tests.** At T113 the frontend had only been built, not opened; task #5 (“Write tests and end-to-end verification”) was still pending, and the multiloop log at T98 recorded iteration 1 while the loop remained active. The final T160 summary called the work done, but the test requirement was still unmet until the later T187–T191 work. The browser verification and UI fixes happened only after your prod.

**The first burn plans created new conjunctions, and the first verification pass missed an edge case.** The initial 31/41 result required building an optimizer and re-running; then the interval-centering defect required another full 3m37s screening run and burn pipeline before the final 41/41 result (T93–T96). A unit test for the hit-interval boundary and an assertion that every original event is matched after maneuvering would have caught both earlier.

**One small self-inflicted regression.** While fixing the detail scroll reset, the agent referenced `els['detail-scroll']` without registering that ID, so the detail panel failed to appear (T135); it was fixed in the next turn (T137).

### Where the time and tokens went

- **Tool execution dominated:** 4h1m of 4h17m (93.9%), against 15m29s of model response (6.0%). Of that tool time, **3h37m was the single foreground `uvicorn` call**. Without it, the session was roughly **39m elapsed**, with about 24m in tools and 15m29s in model responses.
- **Real compute was concentrated in repeated full-catalog runs:** screening took 3m35s and 3m37s on two passes; burn optimization and verification added roughly 7m across several runs. The agent made 139 bash calls with 12 errors and produced 294,864 output tokens; the context compacted once at T139 (377,743 context tokens). No cost data was recorded.

### How much steering it needed

One in-scope intervention: **“are you just going to leave this on forever?”** (T115). It ended the 3h37m stall, forced a switch to a background task, and triggered the browser verification and UI fixes that completed the deliverable. Later questions at T162 (“OK are we done?”) and T163 (“I see open tasks…”) exposed the remaining gaps — tests and stale task statuses — and led to the test suite being added outside the reviewed range.

### What is still unverified

- **No tests existed at T160.** The later 7-test suite covers TLE/SGP4, catalog propagation, Pc, screening clustering/refinement, burn preview and cache integrity, HTTP endpoints and WebSocket commands, and passes. It does not replace an automated browser test; the Puppeteer scripts lived in `/tmp` and were not committed.
- **Orbital accuracy of the SATCAT-derived objects is not independently validated.** They are deterministic synthetic elements, not live GP data; the UI discloses this, but no external reference check was run.
- **“Best tool a satellite operator has ever used” is subjective** and was not measured against an operator workflow or external baseline.

### Next time

1. **Never launch a server in a foreground bash call.** Use `bg_task`, check health separately, and stop it at the end.
2. **Treat tests as part of the definition of done.** Do not mark a task or loop complete while “Write tests” remains open; keep the task tracker current.
3. **Add boundary tests before long compute runs.** A small test for interval centering and post-burn event matching would have avoided the repeated screening and burn passes.
4. **State data provenance up front.** Separate live-GP and SATCAT-derived counts in the result, not only in the methodology modal.
5. **Do not record a multiloop iteration as progress while verification is still pending.** T98 logged completion of the data/backend phase while the frontend and tests were still open, which obscured the remaining work.
