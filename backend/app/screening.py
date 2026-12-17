"""All-on-all SGP4 conjunction screening over the 7-day window.

The screening engine uses a rigorous two-stage pipeline:

1. **Coarse sweep** - every object is propagated with SGP4 on a 5-second grid.
   A KD-tree finds every pair within 50 km at a grid epoch; the relative motion
   over each 5-second interval is linearised to obtain an approximate TCA and
   miss distance.  Because the maximum LEO relative speed is about 16 km/s,
   0.5 * 16 km/s * 5 s + 1 km < 50 km, so no conjunction inside the 1 km
   catalogue screening volume can fall between grid samples.  Fleet objects
   are additionally queried to 25 km to support the operator's Pc watch.
2. **Exact refinement** - candidate pairs are re-propagated with SGP4 around
   the predicted TCA and the minimum is refined with a parabolic fit.  The
   probability of collision is then evaluated on the encounter plane.

Co-orbiting / docked pairs with relative velocity below 10 m/s are excluded
from the conjunction queue (they are persistent formations, not encounters).
"""

from __future__ import annotations

import hashlib
import json
import math
import multiprocessing as mp
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import numpy as np
from scipy.spatial import cKDTree

from .catalog import Catalog
from .config import (
    DEFAULT_WORKERS,
    FLEET_EVENT_RADIUS_KM,
    FLEET_SPATIAL_KM,
    PC_NOTIFY_FLOOR,
    PC_THRESHOLD,
    SCREEN_DAYS,
    SCREEN_DT_S,
    SCREEN_EVENT_RADIUS_KM,
    SCREEN_SPATIAL_KM,
    SCREENING_CACHE_PATH,
)
from .pc import (
    combined_covariance_km2,
    hard_body_radius_km,
    pc_risk_band,
    probability_of_collision_batch,
)

# Fork-inherited globals (Linux).  Building the SatrecArray once in the parent
# keeps worker start-up effectively free.
_FORK_CATALOG: Catalog | None = None
_FORK_PARAMS: "ScreeningParams | None" = None
_FORK_T0_JD: float = 0.0


@dataclass(frozen=True)
class ScreeningParams:
    dt_s: float = SCREEN_DT_S
    spatial_km: float = SCREEN_SPATIAL_KM
    event_radius_km: float = SCREEN_EVENT_RADIUS_KM
    fleet_radius_km: float = FLEET_EVENT_RADIUS_KM
    fleet_spatial_km: float = FLEET_SPATIAL_KM
    days: int = SCREEN_DAYS
    collect_margin_km: float = 0.15
    fleet_collect_margin_km: float = 0.5
    min_rel_speed_km_s: float = 0.01
    chunk_steps: int = 240
    batch_steps: int = 32


def _linear_hits(
    pos: np.ndarray,
    vel: np.ndarray,
    pairs: np.ndarray,
    t_offset_s: float,
    dt_s: float,
    radius_km: float,
    min_rel_speed: float,
) -> tuple[np.ndarray, ...] | None:
    if pairs.size == 0:
        return None
    a = pairs[:, 0]
    b = pairs[:, 1]
    dr = pos[b] - pos[a]
    dv = vel[b] - vel[a]
    vv = np.einsum("ij,ij->i", dv, dv)
    good_v = vv > (min_rel_speed * min_rel_speed)
    if not np.any(good_v):
        return None
    dr = dr[good_v]
    dv = dv[good_v]
    vv = vv[good_v]
    a = a[good_v]
    b = b[good_v]
    # Centred interval [t - dt/2, t + dt/2].  With the 50 km query radius and
    # dt = 5 s this covers every conjunction inside 1 km even at the maximum
    # LEO relative speed (0.5 * 16 km/s * 5 s + 1 km = 41 km < 50 km).
    half = 0.5 * dt_s
    tau = np.clip(-np.einsum("ij,ij->i", dr, dv) / vv, -half, half)
    dr_min = dr + dv * tau[:, None]
    d2 = np.einsum("ij,ij->i", dr_min, dr_min)
    mask = d2 < radius_km * radius_km
    if not np.any(mask):
        return None
    return (
        a[mask].astype(np.int32),
        b[mask].astype(np.int32),
        (t_offset_s + tau[mask]).astype(np.float64),
        np.sqrt(d2[mask]).astype(np.float32),
        np.sqrt(vv[mask]).astype(np.float32),
    )


def _process_chunk(args: tuple[int, int, int, float]) -> dict:
    chunk_idx, start_step, end_step, t0_jd = args
    cat = _FORK_CATALOG
    params = _FORK_PARAMS
    assert cat is not None and params is not None
    n_sats = len(cat)
    fleet_idx = cat.fleet_indices
    fleet_set = set(int(x) for x in fleet_idx)
    cat_radius = params.event_radius_km + params.collect_margin_km
    fleet_radius = params.fleet_radius_km + params.fleet_collect_margin_km
    out_i: list[np.ndarray] = []
    out_j: list[np.ndarray] = []
    out_t: list[np.ndarray] = []
    out_d: list[np.ndarray] = []
    out_v: list[np.ndarray] = []
    steps_done = 0
    for bs in range(start_step, end_step, params.batch_steps):
        be = min(end_step, bs + params.batch_steps)
        times = t0_jd + np.arange(bs, be, dtype=float) * params.dt_s / 86400.0
        jd = np.floor(times)
        fr = times - jd
        e, r, v = cat.sat_array.sgp4(jd, fr)
        # (N, B, 3) -> (B, N, 3)
        r = np.transpose(r, (1, 0, 2))
        v = np.transpose(v, (1, 0, 2))
        e = np.transpose(e, (1, 0))
        for k in range(be - bs):
            step_index = bs + k
            t_offset = step_index * params.dt_s
            valid = e[k] == 0
            if np.all(valid):
                pos = np.ascontiguousarray(r[k])
                vel = np.ascontiguousarray(v[k])
                idx_map = None
            else:
                idx_map = np.flatnonzero(valid)
                pos = np.ascontiguousarray(r[k][valid])
                vel = np.ascontiguousarray(v[k][valid])
            if len(pos) < 2:
                steps_done += 1
                continue
            tree = cKDTree(pos)
            pairs = tree.query_pairs(params.spatial_km, output_type="ndarray")
            if pairs.size:
                res = _linear_hits(pos, vel, pairs, t_offset, params.dt_s, cat_radius, params.min_rel_speed_km_s)
                if res is not None:
                    a_out, b_out = res[0], res[1]
                    if idx_map is not None:
                        a_out = idx_map[a_out].astype(np.int32)
                        b_out = idx_map[b_out].astype(np.int32)
                    out_i.append(a_out); out_j.append(b_out); out_t.append(res[2]); out_d.append(res[3]); out_v.append(res[4])
            # Expanded fleet watch volume.
            if len(fleet_idx):
                if idx_map is None:
                    f_local = fleet_idx
                    f_pos = pos[fleet_idx]
                else:
                    valid_fleet_mask = valid[fleet_idx]
                    f_global = fleet_idx[valid_fleet_mask]
                    f_local = np.searchsorted(idx_map, f_global)
                    f_pos = pos[f_local]
                if len(f_local):
                    balls = tree.query_ball_point(f_pos, r=params.fleet_spatial_km)
                    fa: list[np.ndarray] = []
                    fb: list[np.ndarray] = []
                    for local_i, neighbors in enumerate(balls):
                        if len(neighbors) <= 1:
                            continue
                        fi_local = int(f_local[local_i])
                        nb = np.asarray(neighbors, dtype=np.int64)
                        nb = nb[nb != fi_local]
                        if nb.size == 0:
                            continue
                        fa.append(np.full(nb.size, fi_local, dtype=np.int64))
                        fb.append(nb)
                    if fa:
                        fpairs = np.column_stack([np.concatenate(fa), np.concatenate(fb)])
                        fpairs = np.unique(np.sort(fpairs, axis=1), axis=0)
                        fres = _linear_hits(pos, vel, fpairs, t_offset, params.dt_s, fleet_radius, params.min_rel_speed_km_s)
                        if fres is not None:
                            a_out, b_out = fres[0], fres[1]
                            if idx_map is not None:
                                a_out = idx_map[a_out].astype(np.int32)
                                b_out = idx_map[b_out].astype(np.int32)
                            out_i.append(a_out); out_j.append(b_out); out_t.append(fres[2]); out_d.append(fres[3]); out_v.append(fres[4])
            steps_done += 1
    if out_i:
        arrays = (
            np.concatenate(out_i),
            np.concatenate(out_j),
            np.concatenate(out_t),
            np.concatenate(out_d),
            np.concatenate(out_v),
        )
    else:
        empty = np.array([], dtype=np.float64)
        arrays = (empty.astype(np.int32), empty.astype(np.int32), empty, empty.astype(np.float32), empty.astype(np.float32))
    return {"chunk": chunk_idx, "steps": steps_done, "arrays": arrays}


def _cluster_hits(
    hits: tuple[np.ndarray, ...],
    n_sats: int,
    cluster_gap_s: float = 30.0,
) -> list[tuple[int, int, float, float, float]]:
    i, j, t, d, v = hits
    if len(i) == 0:
        return []
    key = i.astype(np.int64) * n_sats + j.astype(np.int64)
    order = np.lexsort((t, key))
    key = key[order]
    i = i[order]; j = j[order]; t = t[order]; d = d[order]; v = v[order]
    out: list[tuple[int, int, float, float, float]] = []
    start = 0
    n = len(key)
    while start < n:
        end = start + 1
        last_t = t[start]
        while end < n and key[end] == key[start] and (t[end] - last_t) <= cluster_gap_s:
            last_t = t[end]
            end += 1
        sl = slice(start, end)
        best = start + int(np.argmin(d[sl]))
        span = float(t[end - 1] - t[start])
        # Persistent proximity hits would cover a large fraction of the window;
        # reject any cluster that spans more than 5 minutes continuously.
        if span <= 300.0:
            out.append((int(i[best]), int(j[best]), float(t[best]), float(d[best]), float(v[best])))
        start = end
    return out


def refine_conjunction(
    catalog: Catalog,
    i: int,
    j: int,
    t_approx_jd: float,
    *,
    window_s: float = 4.0,
) -> dict | None:
    """Refine a candidate pair around an approximate TCA using SGP4."""
    offsets = np.array([-window_s, -window_s * 0.5, 0.0, window_s * 0.5, window_s])
    dists = np.full(len(offsets), np.inf)
    for k, off in enumerate(offsets):
        t = t_approx_jd + off / 86400.0
        e1, r1, _ = catalog.state_with_error(i, t)
        e2, r2, _ = catalog.state_with_error(j, t)
        if e1 or e2:
            continue
        dists[k] = float(np.linalg.norm(r2 - r1))
    m = int(np.argmin(dists))
    if not math.isfinite(dists[m]):
        return None
    # If the minimum sits on the edge, widen once.
    if m == 0 or m == len(offsets) - 1:
        wide = np.arange(-20.0, 20.01, 2.0)
        for off in wide:
            t = t_approx_jd + off / 86400.0
            e1, r1, _ = catalog.state_with_error(i, t)
            e2, r2, _ = catalog.state_with_error(j, t)
            if e1 or e2:
                continue
            dd = float(np.linalg.norm(r2 - r1))
            if dd < dists[m]:
                dists = np.array([dd])
                offsets = np.array([off])
                m = 0
        if len(offsets) == 1:
            t_min = t_approx_jd + offsets[0] / 86400.0
        else:
            t_min = t_approx_jd + offsets[m] / 86400.0
    else:
        # Parabolic interpolation of squared distance around the minimum.
        h = offsets[1] - offsets[0]
        y0 = dists[m - 1] ** 2
        y1 = dists[m] ** 2
        y2 = dists[m + 1] ** 2
        denom = y0 - 2.0 * y1 + y2
        shift = 0.0
        if denom > 1e-15:
            shift = 0.5 * h * (y0 - y2) / denom
            shift = float(np.clip(shift, -h, h))
        t_min = t_approx_jd + (offsets[m] + shift) / 86400.0
    e1, r1, v1 = catalog.state_with_error(i, t_min)
    e2, r2, v2 = catalog.state_with_error(j, t_min)
    if e1 or e2:
        return None
    r_rel = r2 - r1
    v_rel = v2 - v1
    miss = float(np.linalg.norm(r_rel))
    vrel = float(np.linalg.norm(v_rel))
    # Remove the tiny linear residual if the numerical minimum is slightly off.
    if np.dot(r_rel, v_rel) > 0 and miss > 0:
        # One Newton correction on TCA.
        dt = -float(np.dot(r_rel, v_rel)) / max(vrel * vrel, 1e-12)
        if abs(dt) <= 1.0:
            t_min += dt / 86400.0
            e1, r1, v1 = catalog.state_with_error(i, t_min)
            e2, r2, v2 = catalog.state_with_error(j, t_min)
            if not (e1 or e2):
                r_rel = r2 - r1
                v_rel = v2 - v1
                miss = float(np.linalg.norm(r_rel))
                vrel = float(np.linalg.norm(v_rel))
    return {
        "tca_jd": t_min,
        "r_rel": r_rel,
        "v_rel": v_rel,
        "miss_km": miss,
        "vrel_km_s": vrel,
        "r1": r1,
        "v1": v1,
        "r2": r2,
        "v2": v2,
    }


def _event_id(norad_i: int, norad_j: int, tca_offset_s: float) -> str:
    raw = f"{norad_i}:{norad_j}:{int(round(tca_offset_s * 10.0))}"
    return "CA-" + hashlib.sha1(raw.encode()).hexdigest()[:10]


def _covariance_for_pair(
    catalog: Catalog,
    i: int,
    j: int,
    tca_jd: float,
    r1: np.ndarray,
    v1: np.ndarray,
    r2: np.ndarray,
    v2: np.ndarray,
) -> np.ndarray:
    age1 = max(0.0, (tca_jd - float(catalog.epoch_jd[i])) * 24.0)
    age2 = max(0.0, (tca_jd - float(catalog.epoch_jd[j])) * 24.0)
    fleet1 = bool(catalog.objects[i].get("fleet"))
    fleet2 = bool(catalog.objects[j].get("fleet"))
    return combined_covariance_km2(r1, v1, r2, v2, age1, age2, fleet1, fleet2)


def _hbr_for_pair(catalog: Catalog, i: int, j: int) -> float:
    oi = catalog.objects[i]
    oj = catalog.objects[j]
    return hard_body_radius_km(
        oi.get("rcs"), oj.get("rcs"), fleet1=bool(oi.get("fleet")), fleet2=bool(oj.get("fleet"))
    )


def build_events(
    catalog: Catalog,
    t0_jd: float,
    clusters: list[tuple[int, int, float, float, float]],
    *,
    params: ScreeningParams,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> list[dict]:
    """Refine candidate clusters, compute Pc and return compact event records."""
    refined: list[dict] = []
    total = len(clusters)
    for idx, (i, j, t_est, _, _) in enumerate(clusters):
        t_abs = t0_jd + t_est / 86400.0
        res = refine_conjunction(catalog, i, j, t_abs)
        if res is None:
            continue
        fleet1 = bool(catalog.objects[i].get("fleet"))
        fleet2 = bool(catalog.objects[j].get("fleet"))
        fleet = fleet1 or fleet2
        radius = params.fleet_radius_km if fleet else params.event_radius_km
        if res["miss_km"] > radius * 1.02:
            continue
        if res["vrel_km_s"] < params.min_rel_speed_km_s:
            continue
        res["i"] = i
        res["j"] = j
        res["fleet"] = fleet
        refined.append(res)
        if progress_cb and (idx % 2000 == 0 or idx == total - 1):
            progress_cb(idx + 1, total, "refine")

    if not refined:
        return []
    # Vectorised Pc evaluation.
    r_rel = np.array([e["r_rel"] for e in refined], dtype=float)
    v_rel = np.array([e["v_rel"] for e in refined], dtype=float)
    covs = np.empty((len(refined), 3, 3), dtype=float)
    hbrs = np.empty(len(refined), dtype=float)
    for k, e in enumerate(refined):
        covs[k] = _covariance_for_pair(catalog, e["i"], e["j"], e["tca_jd"], e["r1"], e["v1"], e["r2"], e["v2"])
        hbrs[k] = _hbr_for_pair(catalog, e["i"], e["j"])
    pcs = probability_of_collision_batch(r_rel, v_rel, covs, hbrs)

    events: list[dict] = []
    for k, e in enumerate(refined):
        i, j = e["i"], e["j"]
        fleet = e["fleet"]
        pc = float(pcs[k])
        miss = float(e["miss_km"])
        if fleet:
            if pc < PC_NOTIFY_FLOOR and miss > 5.0:
                continue
        else:
            if miss > params.event_radius_km * 1.001:
                continue
        tca_s = float((e["tca_jd"] - t0_jd) * 86400.0)
        ni = int(catalog.objects[i]["norad_id"])
        nj = int(catalog.objects[j]["norad_id"])
        events.append(
            {
                "id": _event_id(ni, nj, tca_s),
                "i": int(i),
                "j": int(j),
                "tca_s": round(tca_s, 3),
                "miss_km": round(miss, 6),
                "vrel_km_s": round(float(e["vrel_km_s"]), 5),
                "pc": pc,
                "fleet": bool(fleet),
                "requires_maneuver": bool(fleet and pc >= PC_THRESHOLD),
            }
        )
    events.sort(key=lambda x: x["tca_s"])
    return events


def timeline_histogram(events: list[dict], days: int = 7, bins_per_day: int = 12) -> dict:
    nbins = days * bins_per_day
    bin_s = 86400.0 / bins_per_day
    catalog_counts = [0] * nbins
    fleet_counts = [0] * nbins
    max_pc = [0.0] * nbins
    min_miss = [None] * nbins
    for e in events:
        b = min(nbins - 1, max(0, int(e["tca_s"] // bin_s)))
        if e["fleet"]:
            fleet_counts[b] += 1
        else:
            catalog_counts[b] += 1
        if e["pc"] > max_pc[b]:
            max_pc[b] = e["pc"]
        if min_miss[b] is None or e["miss_km"] < min_miss[b]:
            min_miss[b] = e["miss_km"]
    return {
        "bin_seconds": bin_s,
        "bins": nbins,
        "catalog": catalog_counts,
        "fleet": fleet_counts,
        "max_pc": max_pc,
        "min_miss_km": min_miss,
    }


def summarize_events(events: list[dict]) -> dict:
    fleet_events = [e for e in events if e["fleet"]]
    req = [e for e in fleet_events if e["requires_maneuver"]]
    catalog_events = [e for e in events if not e["fleet"]]
    best_pc = max((e["pc"] for e in events), default=0.0)
    closest = min((e["miss_km"] for e in events), default=None)
    return {
        "total_events": len(events),
        "catalog_events": len(catalog_events),
        "fleet_events": len(fleet_events),
        "fleet_requires_maneuver": len(req),
        "fleet_above_threshold": len(req),
        "best_pc": best_pc,
        "closest_miss_km": closest,
        "catalog_event_radius_km": SCREEN_EVENT_RADIUS_KM,
        "fleet_event_radius_km": FLEET_EVENT_RADIUS_KM,
        "pc_threshold": PC_THRESHOLD,
    }


def screen_catalog(
    catalog: Catalog,
    t0_jd: float,
    *,
    params: ScreeningParams | None = None,
    workers: int | None = None,
    progress_cb: Callable[[dict], None] | None = None,
    days: int | None = None,
) -> dict:
    """Run the complete 7-day all-on-all screening and return a cache payload."""
    global _FORK_CATALOG, _FORK_PARAMS, _FORK_T0_JD
    params = params or ScreeningParams()
    if days is not None:
        params = ScreeningParams(**{**asdict(params), "days": int(days)})
    workers = max(1, int(workers if workers is not None else DEFAULT_WORKERS))
    n_steps = int(round(params.days * 86400.0 / params.dt_s))
    chunks = []
    for cidx, start in enumerate(range(0, n_steps, params.chunk_steps)):
        end = min(n_steps, start + params.chunk_steps)
        chunks.append((cidx, start, end, t0_jd))

    t_start = time.time()
    _FORK_CATALOG = catalog
    _FORK_PARAMS = params
    _FORK_T0_JD = t0_jd
    chunk_results: list[dict] = []
    completed_steps = 0
    hit_count = 0

    def report(stage: str, extra: dict | None = None):
        if progress_cb:
            payload = {
                "stage": stage,
                "completed_steps": completed_steps,
                "total_steps": n_steps,
                "progress": completed_steps / max(1, n_steps),
                "hits": hit_count,
                "elapsed_s": time.time() - t_start,
                "workers": workers,
            }
            if extra:
                payload.update(extra)
            progress_cb(payload)

    report("coarse_start")
    if workers == 1:
        for chunk in chunks:
            res = _process_chunk(chunk)
            chunk_results.append(res)
            completed_steps += res["steps"]
            hit_count += len(res["arrays"][0])
            if (len(chunk_results) % 4 == 0) or completed_steps >= n_steps:
                report("coarse")
    else:
        ctx = mp.get_context("fork")
        with ctx.Pool(processes=workers) as pool:
            for res in pool.imap_unordered(_process_chunk, chunks, chunksize=1):
                chunk_results.append(res)
                completed_steps += res["steps"]
                hit_count += len(res["arrays"][0])
                if (len(chunk_results) % 4 == 0) or completed_steps >= n_steps:
                    report("coarse")

    if chunk_results:
        arrays = tuple(np.concatenate([r["arrays"][k] for r in chunk_results]) for k in range(5))
    else:
        empty = np.array([])
        arrays = (empty.astype(np.int32), empty.astype(np.int32), empty, empty, empty)
    report("cluster", {"hits": len(arrays[0])})
    clusters = _cluster_hits(arrays, len(catalog))
    report("refine", {"clusters": len(clusters)})

    def refine_progress(done: int, total: int, stage: str):
        if progress_cb:
            progress_cb(
                {
                    "stage": "refine",
                    "completed_steps": n_steps,
                    "total_steps": n_steps,
                    "progress": 0.85 + 0.15 * (done / max(1, total)),
                    "hits": hit_count,
                    "clusters": total,
                    "refined": done,
                    "elapsed_s": time.time() - t_start,
                    "workers": workers,
                }
            )

    events = build_events(catalog, t0_jd, clusters, params=params, progress_cb=refine_progress)
    elapsed = time.time() - t_start
    payload = {
        "version": 2,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "t0_jd": t0_jd,
        "days": params.days,
        "params": asdict(params),
        "workers": workers,
        "elapsed_s": round(elapsed, 3),
        "raw_hits": int(len(arrays[0])),
        "candidate_clusters": len(clusters),
        "events": events,
        "stats": summarize_events(events),
        "timeline": timeline_histogram(events, params.days),
    }
    report("done", {"events": len(events), "elapsed_s": elapsed})
    return payload


def save_cache(payload: dict, path: Path | str = SCREENING_CACHE_PATH) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    tmp.replace(path)


def load_cache(path: Path | str = SCREENING_CACHE_PATH) -> dict | None:
    path = Path(path)
    if not path.exists():
        return None
    with open(path, "r") as fh:
        return json.load(fh)


def event_risk(event: dict) -> str:
    return pc_risk_band(float(event.get("pc", 0.0)))
