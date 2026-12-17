"""FastAPI entry point for the LYRA collision-avoidance control room."""

from __future__ import annotations

import asyncio
import json
import math
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .burn import build_burn_cache, save_burn_cache, verify_fleet_burns
from .catalog import Catalog
from .config import (
    BURN_CACHE_PATH,
    DEFAULT_WORKERS,
    FRONTEND_DIST,
    LIVE_TICK_HZ,
    PC_THRESHOLD,
    SCREENING_CACHE_PATH,
)
from .screening import save_cache, screen_catalog
from .service import ControlRoom


class Client:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.live = True
        self.lock = asyncio.Lock()


class ConnectionManager:
    def __init__(self) -> None:
        self.clients: set[Client] = set()

    async def connect(self, ws: WebSocket) -> Client:
        await ws.accept()
        client = Client(ws)
        self.clients.add(client)
        return client

    def disconnect(self, client: Client) -> None:
        self.clients.discard(client)

    async def send_json(self, client: Client, payload: dict) -> bool:
        try:
            async with client.lock:
                await client.ws.send_text(json.dumps(payload, separators=(",", ":")))
            return True
        except Exception:
            self.disconnect(client)
            return False

    async def send_bytes(self, client: Client, data: bytes) -> bool:
        try:
            async with client.lock:
                await client.ws.send_bytes(data)
            return True
        except Exception:
            self.disconnect(client)
            return False

    async def broadcast_json(self, payload: dict, *, live_only: bool = False) -> None:
        if not self.clients:
            return
        text = json.dumps(payload, separators=(",", ":"))
        for client in list(self.clients):
            if live_only and not client.live:
                continue
            try:
                async with client.lock:
                    await client.ws.send_text(text)
            except Exception:
                self.disconnect(client)

    async def broadcast_bytes(self, data: bytes, *, live_only: bool = True) -> None:
        if not self.clients:
            return
        for client in list(self.clients):
            if live_only and not client.live:
                continue
            try:
                async with client.lock:
                    await client.ws.send_bytes(data)
            except Exception:
                self.disconnect(client)


class AppState:
    def __init__(self) -> None:
        self.room: ControlRoom | None = None
        self.manager = ConnectionManager()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.broadcast_queue: asyncio.Queue[dict] = asyncio.Queue()
        self.tasks: list[asyncio.Task] = []
        self.job_lock = asyncio.Lock()
        self.job_state: dict = {"running": False, "stage": "idle", "progress": 0.0}
        self.live_paused = False


STATE = AppState()


def get_room() -> ControlRoom:
    if STATE.room is None:
        raise HTTPException(status_code=503, detail="control room is still initialising")
    return STATE.room


def emit_threadsafe(payload: dict) -> None:
    """Called from worker threads to enqueue a WebSocket broadcast."""
    loop = STATE.loop
    if loop is None:
        return
    try:
        loop.call_soon_threadsafe(STATE.broadcast_queue.put_nowait, payload)
    except Exception:
        pass


async def broadcaster_task() -> None:
    while True:
        payload = await STATE.broadcast_queue.get()
        await STATE.manager.broadcast_json(payload)


async def live_task() -> None:
    room = STATE.room
    if room is None:
        return
    interval = 1.0 / max(0.2, LIVE_TICK_HZ)
    while True:
        await asyncio.sleep(interval)
        if STATE.live_paused or not STATE.manager.clients:
            continue
        # Only do expensive propagation when at least one client is in live mode.
        if not any(c.live for c in STATE.manager.clients):
            continue
        try:
            t_s = room.now_offset_s()
            data = await asyncio.to_thread(room.positions_binary, t_s)
            await STATE.manager.broadcast_bytes(data, live_only=True)
            await STATE.manager.broadcast_json(
                {
                    "type": "tick",
                    "t_s": round(t_s, 3),
                    "t_iso": room.offset_to_iso(t_s),
                    "live": True,
                    "job": STATE.job_state,
                },
                live_only=True,
            )
        except Exception as exc:  # keep the live loop alive
            print(f"live tick error: {exc}", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    STATE.loop = asyncio.get_running_loop()
    STATE.room = ControlRoom()
    STATE.tasks = [asyncio.create_task(broadcaster_task()), asyncio.create_task(live_task())]
    print(
        f"LYRA control room ready: {len(STATE.room.catalog)} objects, "
        f"{len(STATE.room.events)} events, {len(STATE.room.plans)} burn plans",
        flush=True,
    )
    try:
        yield
    finally:
        for task in STATE.tasks:
            task.cancel()
        await asyncio.gather(*STATE.tasks, return_exceptions=True)


app = FastAPI(title="LYRA Orbital Guard", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------------ HTTP API
@app.get("/api/health")
def health() -> dict:
    room = get_room()
    return {
        "status": "ok",
        "catalog_objects": len(room.catalog),
        "fleet_objects": len(room.catalog.fleet_indices),
        "events": len(room.events),
        "fleet_requires_maneuver": room.screen_stats.get("fleet_requires_maneuver"),
        "plans_verified": room.burn_meta.get("verified"),
        "plans_total": room.burn_meta.get("plans_total"),
        "screening_generated_at": room.screen_meta.get("generated_at"),
        "burn_generated_at": room.burn_meta.get("generated_at"),
        "job": STATE.job_state,
    }


@app.get("/api/state")
def api_state() -> dict:
    return get_room().snapshot()


@app.get("/api/catalog/summary")
def catalog_summary() -> dict:
    room = get_room()
    return {
        "summary": room.catalog.summary,
        "fleet": room.catalog.fleet_public(),
        "screening": room.screen_meta,
        "burns": room.burn_meta,
    }


@app.get("/api/events")
def api_events(request: Request) -> dict:
    room = get_room()
    return room.query_events(dict(request.query_params))


@app.get("/api/events/{event_id}")
def api_event_detail(event_id: str) -> dict:
    room = get_room()
    detail = room.get_event(event_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="event not found")
    return detail


@app.get("/api/fleet")
def api_fleet() -> dict:
    room = get_room()
    fleet = room.catalog.fleet_public()
    by_index = {f["index"]: f for f in fleet}
    # Attach each fleet satellite's high-risk events and burn verdicts.
    for ev in room.events:
        if not ev.get("requires_maneuver"):
            continue
        i, j = int(ev["i"]), int(ev["j"])
        fi = i if bool(room.catalog.objects[i].get("fleet")) else j
        oi = j if fi == i else i
        entry = by_index.get(fi)
        if entry is None:
            continue
        plan = room.plans.get(ev["id"], {})
        entry.setdefault("events", []).append(
            {
                "id": ev["id"],
                "tca_s": ev["tca_s"],
                "tca_iso": room.offset_to_iso(float(ev["tca_s"])),
                "other_name": room.catalog.names[oi],
                "other_norad_id": int(room.catalog.objects[oi]["norad_id"]),
                "pc": ev["pc"],
                "miss_km": ev["miss_km"],
                "risk": "high" if ev["pc"] >= PC_THRESHOLD else "watch",
                "burn_status": plan.get("status"),
                "burn_verified": plan.get("verified"),
                "delta_v_m_s": plan.get("delta_v_m_s"),
                "direction": plan.get("direction"),
            }
        )
    return {"fleet": fleet, "count": len(fleet)}


@app.get("/api/burns")
def api_burns() -> dict:
    return get_room().burn_overview()


@app.get("/api/positions")
def api_positions(t_s: float = Query(0.0)) -> Response:
    room = get_room()
    data = room.positions_binary(t_s)
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "X-Sim-Time": f"{max(0.0, min(room.window_s, t_s)):.3f}",
            "X-Object-Count": str(len(room.catalog)),
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/object/{index}")
def api_object(index: int, t_s: float = Query(0.0)) -> dict:
    room = get_room()
    info = room.position_info(index, t_s)
    if info is None:
        raise HTTPException(status_code=404, detail="object not found")
    return info


@app.post("/api/burn/preview")
async def api_burn_preview(payload: dict) -> dict:
    room = get_room()
    try:
        return await asyncio.to_thread(
            room.preview_burn,
            str(payload.get("event_id")),
            str(payload.get("direction", "prograde")),
            float(payload.get("delta_v_m_s", 0.2)),
            payload.get("lead_time_s"),
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="event not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/export/events")
def api_export_events(limit: int = Query(500, ge=1, le=5000)) -> Response:
    room = get_room()
    rows = room.query_events({"limit": limit, "sort": "pc_desc"})["events"]
    header = "id,tca_iso,tca_s,miss_km,pc,risk,fleet,requires_maneuver,object1,object2,burn_status\n"
    lines = [header]
    for e in rows:
        lines.append(
            ",".join(
                [
                    e["id"],
                    e["tca_iso"],
                    f"{e['tca_s']:.3f}",
                    f"{e['miss_km']:.6f}",
                    f"{e['pc']:.6e}",
                    e["risk"],
                    str(e["fleet"]).lower(),
                    str(e["requires_maneuver"]).lower(),
                    '"' + e["object1"]["name"].replace('"', '""') + '"',
                    '"' + e["object2"]["name"].replace('"', '""') + '"',
                    (e.get("burn") or {}).get("status", "") or "",
                ]
            )
        )
    return Response(content="".join(lines), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=lyra-conjunctions.csv"})


# ------------------------------------------------------------------ background jobs
async def _run_full_pipeline(workers: int) -> None:
    room = get_room()
    async with STATE.job_lock:
        STATE.job_state = {"running": True, "stage": "screening", "progress": 0.0, "started_at": time.time()}
        await STATE.manager.broadcast_json({"type": "job_started", "job": STATE.job_state})

        def screen_progress(p: dict) -> None:
            STATE.job_state.update({"stage": f"screening:{p.get('stage')}", "progress": float(p.get("progress", 0.0)) * 0.75})
            emit_threadsafe({"type": "screening_progress", **p})

        def run_job():
            payload = screen_catalog(room.catalog, room.t0_jd, workers=workers, progress_cb=screen_progress)
            payload["t0_iso"] = room.t0_iso
            save_cache(payload, SCREENING_CACHE_PATH)
            emit_threadsafe(
                {
                    "type": "screening_complete",
                    "stats": payload["stats"],
                    "elapsed_s": payload["elapsed_s"],
                }
            )
            emit_threadsafe({"type": "burn_progress", "stage": "burn_plan", "done": 0, "total": payload["stats"].get("fleet_requires_maneuver", 0)})

            def burn_progress(p: dict) -> None:
                if p.get("stage") == "burn_plan":
                    frac = p.get("done", 0) / max(1, p.get("total", 1))
                    STATE.job_state.update({"stage": "burn_plan", "progress": 0.75 + 0.05 * frac})
                else:
                    prog = float(p.get("progress", 0.0))
                    STATE.job_state.update({"stage": f"burn:{p.get('stage')}", "progress": 0.80 + 0.20 * prog})
                emit_threadsafe({"type": "burn_progress", **p})

            burns = build_burn_cache(room.catalog, room.t0_jd, payload["events"], workers=workers, progress_cb=burn_progress, verify=True)
            burns["t0_iso"] = room.t0_iso
            save_burn_cache(burns, BURN_CACHE_PATH)
            return payload, burns

        try:
            payload, burns = await asyncio.to_thread(run_job)
            room.reload()
            STATE.job_state = {
                "running": False,
                "stage": "complete",
                "progress": 1.0,
                "events": len(room.events),
                "verified": room.burn_meta.get("verified"),
                "finished_at": time.time(),
            }
            await STATE.manager.broadcast_json(room.snapshot())
            await STATE.manager.broadcast_json(
                {
                    "type": "pipeline_complete",
                    "stats": room.screen_stats,
                    "burns": room.burn_meta,
                    "job": STATE.job_state,
                }
            )
        except Exception as exc:
            STATE.job_state = {"running": False, "stage": "error", "error": str(exc), "progress": 0.0}
            await STATE.manager.broadcast_json({"type": "job_error", "error": str(exc), "job": STATE.job_state})


async def _run_verify(workers: int) -> None:
    room = get_room()
    async with STATE.job_lock:
        STATE.job_state = {"running": True, "stage": "verify", "progress": 0.0, "started_at": time.time()}
        await STATE.manager.broadcast_json({"type": "job_started", "job": STATE.job_state})
        burn_records = room.burn_cache.get("burn_records", [])
        events = room.events

        def progress(p: dict) -> None:
            STATE.job_state.update({"stage": f"verify:{p.get('stage')}", "progress": float(p.get("progress", 0.0))})
            emit_threadsafe({"type": "verify_progress", **p})

        def job():
            ver = verify_fleet_burns(room.catalog, room.t0_jd, burn_records, events, workers=workers, progress_cb=progress)
            for ev in events:
                plan = room.plans.get(ev["id"])
                if not plan:
                    continue
                fi = int(plan.get("fleet_index", -1))
                oi = int(plan.get("other_index", -1))
                after = plan.get("after") or {}
                after_tca = float(after.get("tca_s", 0.0))
                matched = None
                for re_ev in ver["all_events"]:
                    if re_ev["fleet_index"] == fi and re_ev["other_index"] == oi and abs(re_ev["tca_s"] - after_tca) <= 180.0:
                        matched = re_ev
                        break
                new_for_sat = [e for e in ver["new_conjunctions"] if e["fleet_index"] == fi]
                mitigated_ok = float(after.get("pc", 1.0)) < PC_THRESHOLD and float(after.get("miss_km", 0.0)) > 0.5
                plan["verification"] = {
                    "original_event_after": matched,
                    "mitigated": bool(mitigated_ok),
                    "new_conjunctions_for_fleet_sat": new_for_sat,
                    "no_new_conjunctions": len(new_for_sat) == 0,
                }
                if plan.get("status") == "cleared_by_prior_burn":
                    plan["verification"]["cleared_by_prior_burn"] = True
                plan["verified"] = bool(plan.get("mitigated") and mitigated_ok and len(new_for_sat) == 0)
                plan["status"] = "verified" if plan["verified"] else ("cleared_by_prior_burn" if plan.get("status") == "cleared_by_prior_burn" else ("mitigated" if plan.get("mitigated") else "failed"))
            ver["plans_verified"] = sum(1 for p in room.plans.values() if p.get("verified"))
            ver["plans_total"] = len(room.plans)
            payload = dict(room.burn_cache)
            payload["verification"] = ver
            payload["plans"] = room.plans
            payload["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            save_burn_cache(payload, BURN_CACHE_PATH)
            return payload

        try:
            await asyncio.to_thread(job)
            room.reload()
            STATE.job_state = {
                "running": False,
                "stage": "complete",
                "progress": 1.0,
                "verified": room.burn_meta.get("verified"),
                "finished_at": time.time(),
            }
            await STATE.manager.broadcast_json(room.snapshot())
            await STATE.manager.broadcast_json({"type": "verify_complete", "burns": room.burn_meta, "verification": room.verification, "job": STATE.job_state})
        except Exception as exc:
            STATE.job_state = {"running": False, "stage": "error", "error": str(exc), "progress": 0.0}
            await STATE.manager.broadcast_json({"type": "job_error", "error": str(exc), "job": STATE.job_state})


def start_job(kind: str, workers: int | None = None) -> bool:
    if STATE.job_lock.locked():
        return False
    w = int(workers or DEFAULT_WORKERS)
    if kind == "screen":
        asyncio.create_task(_run_full_pipeline(w))
    elif kind == "verify":
        asyncio.create_task(_run_verify(w))
    else:
        return False
    return True


# ------------------------------------------------------------------ WebSocket
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    room = get_room()
    client = await STATE.manager.connect(ws)
    try:
        await STATE.manager.send_json(client, room.snapshot())
        t_s = room.now_offset_s()
        data = await asyncio.to_thread(room.positions_binary, t_s)
        await STATE.manager.send_bytes(client, data)
        await STATE.manager.send_json(
            client,
            {"type": "time", "t_s": round(t_s, 3), "t_iso": room.offset_to_iso(t_s), "live": True, "job": STATE.job_state},
        )
        while True:
            try:
                msg = await ws.receive_json()
            except WebSocketDisconnect:
                break
            except Exception:
                continue
            typ = msg.get("type")
            if typ == "set_time":
                try:
                    t_s = float(msg.get("t_s", 0.0))
                except (TypeError, ValueError):
                    continue
                t_s = max(0.0, min(room.window_s, t_s))
                client.live = False
                data = await asyncio.to_thread(room.positions_binary, t_s)
                await STATE.manager.send_bytes(client, data)
                await STATE.manager.send_json(
                    client,
                    {"type": "time", "t_s": round(t_s, 3), "t_iso": room.offset_to_iso(t_s), "live": False},
                )
            elif typ == "set_live":
                client.live = bool(msg.get("enabled", True))
                if client.live:
                    t_s = room.now_offset_s()
                    data = await asyncio.to_thread(room.positions_binary, t_s)
                    await STATE.manager.send_bytes(client, data)
                    await STATE.manager.send_json(
                        client,
                        {"type": "time", "t_s": round(t_s, 3), "t_iso": room.offset_to_iso(t_s), "live": True},
                    )
                else:
                    await STATE.manager.send_json(client, {"type": "time", "live": False, "t_s": room.now_offset_s()})
            elif typ == "get_event":
                detail = room.get_event(str(msg.get("event_id", "")))
                await STATE.manager.send_json(client, {"type": "event_detail", "event": detail})
            elif typ == "preview_burn":
                try:
                    preview = await asyncio.to_thread(
                        room.preview_burn,
                        str(msg.get("event_id")),
                        str(msg.get("direction", "prograde")),
                        float(msg.get("delta_v_m_s", 0.2)),
                        msg.get("lead_time_s"),
                    )
                    await STATE.manager.send_json(client, {"type": "burn_preview", "preview": preview})
                except Exception as exc:
                    await STATE.manager.send_json(client, {"type": "burn_preview_error", "error": str(exc)})
            elif typ == "run_screen":
                started = start_job("screen", msg.get("workers"))
                await STATE.manager.send_json(
                    client,
                    {"type": "job_ack", "job": "screen", "started": started, "state": STATE.job_state},
                )
            elif typ == "run_verify":
                started = start_job("verify", msg.get("workers"))
                await STATE.manager.send_json(
                    client,
                    {"type": "job_ack", "job": "verify", "started": started, "state": STATE.job_state},
                )
            elif typ == "get_state":
                await STATE.manager.send_json(client, room.snapshot())
            elif typ == "ping":
                await STATE.manager.send_json(client, {"type": "pong", "t": time.time()})
            elif typ == "live_pause":
                STATE.live_paused = bool(msg.get("paused", False))
                await STATE.manager.broadcast_json({"type": "live_paused", "paused": STATE.live_paused})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        print(f"websocket error: {exc}", flush=True)
    finally:
        STATE.manager.disconnect(client)


# ------------------------------------------------------------------ static frontend
ASSETS_DIR = FRONTEND_DIST / "assets"
if ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")


@app.get("/")
def index() -> Response:
    index_file = FRONTEND_DIST / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return JSONResponse(
        {
            "name": "LYRA Orbital Guard API",
            "message": "Frontend build not found. Run `cd frontend && npm install && npm run build`.",
            "docs": "/docs",
            "state": "/api/state",
        }
    )


@app.get("/{full_path:path}")
def spa_fallback(full_path: str) -> Response:
    if full_path.startswith("api/") or full_path == "ws":
        raise HTTPException(status_code=404, detail="not found")
    candidate = (FRONTEND_DIST / full_path).resolve()
    try:
        candidate.relative_to(FRONTEND_DIST.resolve())
        if candidate.exists() and candidate.is_file():
            return FileResponse(str(candidate))
    except Exception:
        pass
    index_file = FRONTEND_DIST / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="not found")
