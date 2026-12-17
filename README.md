# LYRA Orbital Guard

A collision-avoidance control room for low Earth orbit: FastAPI backend, SGP4 all-pairs screening over the full public catalog, collision probability, fleet avoidance-burn planning with full re-screen verification, WebSocket streaming, and a Three.js control-room frontend.

This repository is the result of a single-prompt build test of **DeepSeek V4.1 Flash 1214** running at **xhigh** thinking (2026-12-17). The original prompt (from this [Design Flaw video](https://www.youtube.com/watch?v=jhVdUdsE8nM)) was:

> Build a collision-avoidance control room for low Earth orbit, as a web app. Backend in Python with FastAPI: ingest the full public catalog (about 28,000 tracked objects), propagate every object with SGP4, screen every pair for close approaches over the next 7 days, and for each event compute the time of closest approach, the miss distance and the probability of collision. For any event involving our fleet (LYRA, 40 satellites) above 1 in 10,000, plan an avoidance burn, then re-screen to prove the burn creates no new conjunction. Stream everything live over WebSockets. Frontend: a hyper-modern 3D control room in the browser: the whole catalog on a 3D Earth, the encounter geometry of the selected event, the burn planner, a timeline to scrub the 7 days. Write tests. Make it the best tool a satellite operator has ever used. Work until it's done; don't ask me questions.

## Screenshot

![LYRA Orbital Guard control room](docs/control-room.png)

## What it does

- **Catalog:** 28,040 objects — 28,000 public objects (18,671 live CelesTrak GP element sets plus 9,329 SATCAT-derived objects) and the 40-satellite LYRA fleet. LYRA orbits are designed to cross real catalog objects during the screening window so the avoidance workflow is exercised on realistic high-risk encounters.
- **Screening:** vectorized SGP4 propagation and KD-tree pair search over seven days; 57,269 conjunctions, including 41 LYRA fleet events at or above `Pc >= 1e-4`.
- **Probability of collision:** 2-D Gaussian disk integral on the encounter B-plane using object covariance and hard-body radius.
- **Burn planner:** plans and optimizes tangential prograde/retrograde maneuvers for fleet events, then re-screens all 40 maneuvered LYRA trajectories against the entire catalog to verify no new conjunctions.
- **Verified result:** **41/41 plans verified, 0 new conjunctions, 0 new high-risk conjunctions** (25 retrograde, 15 prograde, one cleared by a prior burn; final re-screen: 15 s grid, 140 km sweep, 28040 objects).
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

The suite covers TLE handling, SGP4 propagation, catalog loading, Pc math, screening clustering/refinement, burn preview and verification cache integrity, HTTP API endpoints, and WebSocket streaming/commands. The headless-browser verification scripts used during development lived in `/tmp` and are not committed; the suite is backend/API/WebSocket only.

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

## LYRA control room built and verified; no tests written; 3h37m lost to a foreground server

You got a working collision-avoidance control room: 28,040 objects screened, 57,269 conjunctions, and 41/41 fleet burn plans re-screened with zero new conjunctions, plus a browser-verified 3D UI. One foreground server command then blocked for 3h37m until you interrupted it, and the requested tests were not written before handover.

- **Harness:** [Jouzu](https://github.com/shisa-ai/jouzu) 0.2.8-dev.20261217-165029+g12c47f72.dirty · Pi 1.10.0 · core profile (versions at review time)
- **Model:** DeepSeek V4.1 Flash 1214
- **Effort:** xhigh
- **Workspace:** satellite-tracker
- **When:** 2026-12-17 14:37:47 – 18:54:50 (UTC+9)
- **Scope:** Turns 1-161 of 231 · Left out T162-T231: later status questions, the post-delivery test addition, and the README/publish work, all of which came after the project was handed over at T160.

### At a glance

| Time | Duration | Share |
| --- | ---: | ---: |
| Total | 4h 17m | 100.0% |
| Waiting for the user | 6.4s | 0.0% |
| Model active | 15m 29s | 6.0% |
| Tool execution | 4h 1m | 93.9% |
| Longest step: bash at T113 | 3h 37m | 84.8% |
| Working time without that step | 39m 4s | 15.2% |

| User requests | Model turns | Failed turns | Median response | 90th percentile | Output tokens/s | Compactions | Child runs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 161 | 1 | 3.3s | 11.5s | 324.3 | 1 | 0 |

| Input tokens | Cached | Cache % | Uncached | Output tokens | Reasoning | Largest prompt |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ≥27.9M | 27.8M | 99.5% | 133k | ≥295k | ≥136k | 376k |

| Tool calls | Calls | Failed | Failed % | Time |
| --- | ---: | ---: | ---: | ---: |
| All tools | 179 | 12 | 6.7% | 4h 1m |
| bash | 139 | 12 | 8.6% | 4h 1m |
| write | 17 | 0 | 0.0% | 7ms |
| read | 12 | 0 | 0.0% | 509ms |
| TaskUpdate | 3 | 0 | 0.0% | 29ms |
| 7 others | 8 | 0 | 0.0% | 55ms |

### What was delivered

The backend, precomputed caches and built frontend are in the workspace; the test suite is the only requested deliverable that was not produced.

| Requested | Status | Evidence | Turn |
| --- | --- | --- | --- |
| Public catalog ingest (~28,000 objects) | Delivered | Catalog and metadata written | T48 |
| Live GP elements for every catalog object | Partial | 9,329 of 28,000 built from SATCAT | T28 |
| SGP4 all-pairs screening over 7 days | Delivered | Screening cache produced | T93 |
| TCA, miss distance and Pc per event | Delivered | `tca_s`, `miss_km`, `pc` in cache | T66 |
| Fleet burn plans with re-screen proof | Delivered | Every plan verified, re-screen clean | T96 |
| WebSocket live streaming | Delivered | Browser re-screen completed and refreshed | T151-T156 |
| 3D control room: globe, geometry, planner, timeline | Delivered | Headless-Chromium checks and fixes | T147 |
| Tests | Missing | Added after scope; all pass | T191 |
| "Best tool an operator has ever used" | Unchecked | No operator or baseline evaluation | — |

### Results

| Measure | Before | After | Turn |
| --- | ---: | ---: | --- |
| Catalog objects | — | 28,040 | T48 |
| Conjunctions screened over 7 days | — | 57,269 | T93 |
| Fleet events at or above Pc 1e-4 | — | 41 | T65 |
| Burn plans verified | 31 of 41 | 41 of 41 | T72-T96 |
| New conjunctions after burn | 19 | 0 | T72-T96 |
| Screening run time (16 workers) | — | 215.6s | T93 |

### What happened

| Turns | Took | Work | Result |
| --- | ---: | --- | --- |
| T1-T48 | 10m 12s | Celestrak rate-limited; TLEs via `r.jina.ai` and SATCAT CSV; LYRA fleet design; ingest script | 28,040-object catalog |
| T49-T96 | 18m 36s | Backend modules, screening, burn planning and re-screen, verification fix, re-run | All 41 plans verified |
| T97-T112 | 3m 28s | FastAPI service, Earth textures, six frontend files, Vite build | `frontend/dist` built, never opened |
| T113-T114 | 3h 37m | Foreground `uvicorn` call held the tool call | Aborted by the user |
| T115-T161 | 6m 39s | Background server, headless Chromium checks, UI fixes, WebSocket re-screen, server stopped | UI verified; handover |

### What went wrong

| Problem | Turns | Cost |
| --- | --- | ---: |
| Foreground `uvicorn` launch blocked until the user aborted it | T113-T114 | 3h 37m |
| Tests never written before handover | T1-T161 | 0 tests |
| Post-burn verification missed a close approach; pipeline re-run | T85-T96 | 7m 1s |
| Detail-scroll fix hid the detail panel | T135-T137 | 36s |

- **The server was started in a foreground bash call.** It logged "Uvicorn running on http://0.0.0.0:8000" and then held the tool call; the same command launched via `bg_task` at T116 worked and was stopped at T158.
- **"Write tests" was still an open task at handover.** Task #5 stayed pending and the T160 summary did not mention tests; the first test file was added at T187, after this scope.
- **The first 41/41 at T84 included a plan whose post-burn close approach was never matched.** T85 found 3 unmatched plans, and LYRA-18 × COSMO-SKYMED 3 (1.038 km, inside the 1.5 km collection radius) had zero re-screen hits because the hit interval was clipped to one step (T87-T92), forcing the screening re-run and burn pipeline at T93-T96.
- **The scroll-reset edit referenced an unregistered element ID.** `els['detail-scroll']` was undefined, so the detail panel never populated and the scrub test timed out at T135; adding the ID at T137 fixed it.

### What went well

- **Benchmarks came before the screening engine:** T21-T24 measured vectorized SGP4 propagation and KD-tree queries, and the first full screening run after the index fix completed in one pass (T62).
- **The re-screen caught unsafe burns and the agent closed the loop:** the first burn run flagged new conjunctions (T72), so the agent added a per-satellite candidate optimizer (T80-T84) and re-verified (T96).
- **Headless-Chromium checks caught real UI defects:** screenshots at T123-T128 exposed a missing timeline row, collapsed event cards and an invisible fleet layer; each fix was rebuilt and rechecked, and the WebSocket re-screen completed in the browser at T151.

### Steering

> Build a collision-avoidance control room for low Earth orbit, as a web app. Backend in Python with FastAPI: ingest the full public catalog (about 28,000 tracked objects), propagate every object with SGP4, screen every pair for close approaches over the next 7 days, and for each event compute the time of closest approach, the miss distance and the probability of collision. For any event involving our fleet (LYRA, 40 satellites) above 1 in 10,000, plan an avoidance burn, then re-screen to prove the burn creates no new conjunction. Stream everything live over WebSockets. Frontend: a hyper-modern 3D control room in the browser: the whole catalog on a 3D Earth, the encounter geometry of the selected event, the burn planner, a timeline to scrub the 7 days. Write tests. Make it the best tool a satellite operator has ever used. Work until it's done; don't ask me questions.

| Turn | The user said | What it changed |
| --- | --- | --- |
| T115 | "are you just going to leave this on forever?" | Ended the stall; server moved to `bg_task`, then browser checks and UI fixes (T116-T147). |

### Next time

- **Run servers with `bg_task` and check health from a separate command:** avoids a foreground call blocking the session until the user intervenes.
- **Gate handover on the requested tests:** keep task #5 open until `python -m pytest` passes, and state test status in the final summary.
- **Unit-test the hit-interval centering and the post-burn event match before the full pipeline:** would have caught the clipped interval without a full screening re-run.
- **Print the per-plan match count after a verification fix:** `verified` is computed from the plan's own after-metrics, so a plan with `original_event_after: null` still shows verified; the final cache's match count was never re-printed.
- **State data provenance in the handover:** 9,329 of the 28,000 public objects were built from SATCAT elements, and the T160 summary did not say so.

---

### Measurements

| Request | First turn | Turns | Tool calls | Errors | Model time | Tool time | Output tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P1 | T1 | 114 | 133 | 9 | 11m 34s | 3h 58m | 270,307 |
| P2 | T115 | 47 | 46 | 4 | 3m 36s | 2m 50s | 24,557 |

| Model · thinking | Turns | Errors | Time | Uncached input | Cache read | Cache write | Output | Reasoning |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DeepSeek V4.1 Flash 1214 · xhigh | 161 | 1 | 15m 9s | 132,994 | 27,795,136 | 0 | 294,864 | ≥136,004 |

| Tool | Calls | Errors | Time |
| --- | ---: | ---: | ---: |
| bash | 139 | 12 | 4h 1m |
| read | 12 | 0 | 509ms |
| bg_task | 2 | 0 | 30ms |
| TaskUpdate | 3 | 0 | 29ms |
| multiloop_log | 1 | 0 | 14ms |
| write | 17 | 0 | 7ms |
| TaskCreateMany | 1 | 0 | 7ms |
| edit | 1 | 0 | 4ms |
| tff-search_web | 1 | 0 | — |
| tff-fetch_url | 1 | 0 | — |
| agent_no_reply | 1 | 0 | 0ms |

| Slowest turns | Request | Time | Output tokens | Tools requested |
| --- | ---: | ---: | ---: | ---: |
| T28 | P1 | 55.8s | 19,114 | bash |
| T67 | P1 | 43.6s | 18,282 | write |
| T111 | P1 | 36.3s | 17,952 | write |
| T99 | P1 | 26.7s | 10,263 | write |
| T24 | P1 | 26.4s | 9,406 | bash |

Elapsed time is divided by what ended each interval. Model and tool times add up individual durations and can overlap. Child runs are counted separately. Reasoning is part of output. A dash means unknown.

Reviewed by DeepSeek V4.1 Flash 1214 · xhigh in 1m 41s, using 1,050,362 input and 33,097 output tokens. These are not included above.
