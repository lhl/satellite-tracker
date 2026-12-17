"""Avoidance-burn planning and post-maneuver re-screening.

A tangential burn is mapped to a TLE mean-motion update using the standard
first-order relation ``delta_n / n = -3 * delta_v_t / v``.  Mean anomaly at
the burn epoch is adjusted so the satellite's mean longitude is continuous at
the impulse.  The planner searches prograde and retrograde magnitudes, picks
the smallest burn that drives the event Pc well below the 1e-4 threshold, and
then re-screens the maneuvered LYRA constellation against the full catalogue
to prove that no new conjunction was created.
"""

from __future__ import annotations

import bisect
import json
import math
import multiprocessing as mp
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable

import numpy as np
from scipy.spatial import cKDTree
from sgp4.api import Satrec

from .catalog import Catalog
from .config import (
    BURN_LEAD_TIME_S,
    BURN_MAX_DV_KM_S,
    BURN_MIN_DV_KM_S,
    BURN_TARGET_MISS_KM,
    DEFAULT_WORKERS,
    FLEET_EVENT_RADIUS_KM,
    PC_THRESHOLD,
)
from .pc import (
    combined_covariance_km2,
    hard_body_radius_km,
    pc_risk_band,
    probability_of_collision,
)
from .screening import _event_id, _hbr_for_pair, refine_conjunction
from .tle import modify_tle_mean_motion, tle_epoch_jd, tle_to_satrec

# Fork globals for full fleet re-screen.
_VERIFY_CATALOG: Catalog | None = None
_VERIFY_FLEET_DEFS: dict | None = None
_VERIFY_PARAMS: dict | None = None
_VERIFY_T0: float = 0.0


def _state(sat: Satrec, jd_full: float) -> tuple[np.ndarray, np.ndarray]:
    jd = math.floor(jd_full)
    fr = jd_full - jd
    e, r, v = sat.sgp4(jd, fr)
    if e:
        raise ValueError(f"SGP4 error {e}")
    return np.asarray(r, dtype=float), np.asarray(v, dtype=float)


def _try_state(sat: Satrec, jd_full: float) -> tuple[np.ndarray, np.ndarray] | None:
    jd = math.floor(jd_full)
    fr = jd_full - jd
    e, r, v = sat.sgp4(jd, fr)
    if e:
        return None
    return np.asarray(r, dtype=float), np.asarray(v, dtype=float)


def _minimize_pair(
    sat_a: Satrec,
    sat_b: Satrec,
    t_approx_jd: float,
    *,
    window_s: float = 180.0,
    coarse_step_s: float = 5.0,
) -> dict | None:
    """Find the minimum separation of two Satrec objects near t_approx."""
    n = int(round(2 * window_s / coarse_step_s)) + 1
    offsets = np.linspace(-window_s, window_s, n)
    best_off = 0.0
    best_d = float("inf")
    for off in offsets:
        t = t_approx_jd + off / 86400.0
        sa = _try_state(sat_a, t)
        sb = _try_state(sat_b, t)
        if sa is None or sb is None:
            continue
        d = float(np.linalg.norm(sb[0] - sa[0]))
        if d < best_d:
            best_d = d
            best_off = float(off)
    if not math.isfinite(best_d):
        return None
    # Fine parabolic search around the coarse minimum.
    fine = np.array([-2.0, -1.0, 0.0, 1.0, 2.0]) + best_off
    dists = np.full(len(fine), np.inf)
    for k, off in enumerate(fine):
        t = t_approx_jd + off / 86400.0
        sa = _try_state(sat_a, t)
        sb = _try_state(sat_b, t)
        if sa is None or sb is None:
            continue
        dists[k] = float(np.linalg.norm(sb[0] - sa[0]))
    m = int(np.argmin(dists))
    if not math.isfinite(dists[m]):
        return None
    t_min = t_approx_jd + fine[m] / 86400.0
    if 0 < m < len(fine) - 1:
        h = fine[1] - fine[0]
        y0, y1, y2 = dists[m - 1] ** 2, dists[m] ** 2, dists[m + 1] ** 2
        denom = y0 - 2 * y1 + y2
        if denom > 1e-15:
            shift = float(np.clip(0.5 * h * (y0 - y2) / denom, -h, h))
            t_min += shift / 86400.0
    sa = _state(sat_a, t_min)
    sb = _state(sat_b, t_min)
    r1, v1 = sa
    r2, v2 = sb
    r_rel = r2 - r1
    v_rel = v2 - v1
    vrel = float(np.linalg.norm(v_rel))
    if vrel > 1e-9 and np.dot(r_rel, v_rel) > 0:
        dt = -float(np.dot(r_rel, v_rel)) / (vrel * vrel)
        if abs(dt) <= 2.0:
            t_min += dt / 86400.0
            r1, v1 = _state(sat_a, t_min)
            r2, v2 = _state(sat_b, t_min)
            r_rel = r2 - r1
            v_rel = v2 - v1
    return {
        "tca_jd": t_min,
        "r1": r1,
        "v1": v1,
        "r2": r2,
        "v2": v2,
        "r_rel": r_rel,
        "v_rel": v_rel,
        "miss_km": float(np.linalg.norm(r_rel)),
        "vrel_km_s": float(np.linalg.norm(v_rel)),
    }


def _pc_for_custom(
    catalog: Catalog,
    fleet_index: int,
    other_index: int,
    fleet_epoch_jd: float,
    res: dict,
) -> float:
    fleet1 = True
    fleet2 = bool(catalog.objects[other_index].get("fleet"))
    age1 = max(0.0, (res["tca_jd"] - fleet_epoch_jd) * 24.0)
    age2 = max(0.0, (res["tca_jd"] - float(catalog.epoch_jd[other_index])) * 24.0)
    cov = combined_covariance_km2(
        res["r1"], res["v1"], res["r2"], res["v2"], age1, age2, fleet1, fleet2
    )
    hbr = hard_body_radius_km(
        2.5,
        catalog.objects[other_index].get("rcs"),
        fleet1=True,
        fleet2=fleet2,
    )
    return probability_of_collision(res["r_rel"], res["v_rel"], cov, hbr)


def apply_tangential_burn(
    *,
    line1: str,
    line2: str,
    burn_jd: float,
    delta_v_t_km_s: float,
) -> dict:
    """Apply a tangential delta-v to a TLE, returning new TLE and Satrec."""
    sat = tle_to_satrec(line1, line2)
    r_b, v_b = _state(sat, burn_jd)
    v_mag = float(np.linalg.norm(v_b))
    n_old = float(line2[52:63])
    delta_n = -3.0 * (delta_v_t_km_s / v_mag) * n_old
    epoch_jd = tle_epoch_jd(line1)
    new_l1, new_l2 = modify_tle_mean_motion(
        line1,
        line2,
        delta_mean_motion_rev_day=delta_n,
        burn_jd=burn_jd,
        epoch_jd=epoch_jd,
    )
    new_sat = tle_to_satrec(new_l1, new_l2)
    if new_sat.error:
        raise ValueError("modified TLE failed SGP4 init")
    dv_vec = (v_b / v_mag) * delta_v_t_km_s
    return {
        "line1": new_l1,
        "line2": new_l2,
        "satrec": new_sat,
        "delta_n_rev_day": delta_n,
        "delta_v_t_km_s": delta_v_t_km_s,
        "v_mag_km_s": v_mag,
        "n_old_rev_day": n_old,
        "epoch_jd": epoch_jd,
        "r_burn_km": r_b.tolist(),
        "v_burn_km_s": v_b.tolist(),
        "dv_vector_eci_km_s": dv_vec.tolist(),
    }


def _dv_candidates() -> list[float]:
    # Log-spaced low end for small corrective burns plus linear coverage to 5 m/s.
    mags = sorted(set(
        [round(float(x), 5) for x in np.geomspace(max(BURN_MIN_DV_KM_S * 1000.0, 0.02), 1.0, 26)]
        + [round(float(x), 3) for x in np.linspace(1.1, BURN_MAX_DV_KM_S * 1000.0, 16)]
    ))
    return [v / 1000.0 for v in mags]


def plan_event_burn(
    catalog: Catalog,
    event: dict,
    base_tles: dict[int, tuple[str, str]],
    t0_jd: float,
    *,
    lead_time_s: float = BURN_LEAD_TIME_S,
) -> tuple[dict, tuple[str, str], dict]:
    """Plan the smallest tangential burn that mitigates one event.

    Returns (plan, new_base_tle, burn_record_for_fleet).
    """
    i, j = int(event["i"]), int(event["j"])
    fleet_i = bool(catalog.objects[i].get("fleet"))
    fleet_j = bool(catalog.objects[j].get("fleet"))
    if fleet_i:
        fleet_index, other_index = i, j
    elif fleet_j:
        fleet_index, other_index = j, i
    else:
        raise ValueError("event does not involve the LYRA fleet")
    if fleet_i and fleet_j:
        # Two fleet objects: burn the one with the higher catalogue index (LYRA
        # spacecraft are ordered) only if the other is a catalogue object; for
        # fleet-fleet events this is not expected in the current design.
        fleet_index, other_index = i, j
    base_l1, base_l2 = base_tles.get(fleet_index, (catalog.line1s[fleet_index], catalog.line2s[fleet_index]))
    base_sat = tle_to_satrec(base_l1, base_l2)
    base_epoch_jd = tle_epoch_jd(base_l1)
    tca_s = float(event["tca_s"])
    burn_time_s = tca_s - lead_time_s
    burn_jd = t0_jd + burn_time_s / 86400.0
    # If a prior burn for this satellite is later than this burn epoch, clamp
    # the burn to the event's TCA minus a short lead.
    other_sat = catalog.sats[other_index]
    # Re-evaluate the event on the current trajectory (previous burns may have
    # shifted it).
    current_res = _minimize_pair(base_sat, other_sat, t0_jd + tca_s / 86400.0, window_s=120.0)
    if current_res is None:
        raise ValueError("could not propagate current trajectory for event")
    current_pc = _pc_for_custom(catalog, fleet_index, other_index, base_epoch_jd, current_res)
    current_tca_s = float((current_res["tca_jd"] - t0_jd) * 86400.0)
    # A prior burn for this satellite may already have cleared this event.
    if current_pc < PC_THRESHOLD and current_res["miss_km"] >= 0.5:
        cleared = {
            "event_id": event["id"],
            "fleet_index": int(fleet_index),
            "fleet_name": catalog.names[fleet_index],
            "other_index": int(other_index),
            "other_name": catalog.names[other_index],
            "burn_time_s": None,
            "burn_time_jd": None,
            "lead_time_s": lead_time_s,
            "direction": "none",
            "delta_v_m_s": 0.0,
            "delta_v_km_s": 0.0,
            "delta_n_rev_day": 0.0,
            "dv_vector_eci_km_s": [0.0, 0.0, 0.0],
            "burn_state": None,
            "tle_before": {"line1": base_l1, "line2": base_l2},
            "tle_after": {"line1": base_l1, "line2": base_l2},
            "before": {
                "tca_s": round(current_tca_s, 3),
                "miss_km": current_res["miss_km"],
                "pc": current_pc,
                "vrel_km_s": current_res["vrel_km_s"],
                "risk": pc_risk_band(current_pc),
            },
            "after": {
                "tca_s": round(current_tca_s, 3),
                "miss_km": current_res["miss_km"],
                "pc": current_pc,
                "vrel_km_s": current_res["vrel_km_s"],
                "risk": pc_risk_band(current_pc),
            },
            "mitigated": True,
            "status": "cleared_by_prior_burn",
            "search_candidates": 0,
            "verified": False,
            "cleared_by_prior_burn": True,
        }
        return cleared, (base_l1, base_l2), None
    if burn_jd <= t0_jd + 60.0 / 86400.0:
        burn_time_s = max(60.0, tca_s - 300.0)
        burn_jd = t0_jd + burn_time_s / 86400.0
    r_b, v_b = _state(base_sat, burn_jd)
    v_mag = float(np.linalg.norm(v_b))
    t_hat = v_b / v_mag
    # Approximate along-track miss component and analytic initial guess.
    r_rel = current_res["r_rel"]
    s_along = float(np.dot(r_rel, t_hat))
    dt_burn = (current_res["tca_jd"] - burn_jd) * 86400.0
    target_s = 0.0
    # Choose the miss direction opposite the current miss so the burn pushes
    # the objects apart.  A 2 km target separation is comfortably above the
    # 1 km catalogue screening volume.
    target_miss_km = max(BURN_TARGET_MISS_KM, float(event.get("miss_km", 0.0)) * 4.0)
    sign_shift = -1.0 if s_along >= 0 else 1.0
    # The along-track displacement from a tangential burn is ~ -3 * dv * dt.
    desired_shift = sign_shift * target_miss_km - s_along
    dv_guess = -desired_shift / max(3.0 * dt_burn, 1.0)
    # Clamp the guess to the allowed envelope.
    dv_guess = float(np.clip(dv_guess, -BURN_MAX_DV_KM_S, BURN_MAX_DV_KM_S))

    candidates = _dv_candidates()
    search: list[tuple[float, dict]] = []
    seen = set()
    # Always include the analytic guess and a local refinement around it.
    guess_mag = abs(dv_guess)
    extra = [dv_guess]
    for factor in (0.6, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 2.0):
        val = math.copysign(max(BURN_MIN_DV_KM_S, guess_mag * factor), dv_guess if dv_guess != 0 else 1.0)
        extra.append(val)
    for mag in candidates:
        for sign in (1.0, -1.0):
            dv = sign * mag
            key = round(dv * 1e7)
            if key in seen:
                continue
            seen.add(key)
            extra.append(dv)
    for dv in extra:
        if abs(dv) < BURN_MIN_DV_KM_S or abs(dv) > BURN_MAX_DV_KM_S:
            continue
        try:
            mod = apply_tangential_burn(line1=base_l1, line2=base_l2, burn_jd=burn_jd, delta_v_t_km_s=dv)
        except Exception:
            continue
        res = _minimize_pair(mod["satrec"], other_sat, current_res["tca_jd"], window_s=200.0, coarse_step_s=5.0)
        if res is None:
            continue
        pc = _pc_for_custom(catalog, fleet_index, other_index, base_epoch_jd, res)
        search.append(
            (
                dv,
                {
                    "mod": mod,
                    "res": res,
                    "pc": pc,
                    "miss_km": res["miss_km"],
                    "tca_jd": res["tca_jd"],
                    "vrel_km_s": res["vrel_km_s"],
                },
            )
        )
    if not search:
        raise ValueError("no feasible burn candidates")

    # Preference: Pc below 1e-6 and miss >= 1.0 km, smallest |dv|; then Pc below
    # 1e-5 and miss >= 0.5 km; then lowest Pc, then largest miss.
    safe = [c for c in search if c[1]["pc"] <= 1e-6 and c[1]["miss_km"] >= 1.0]
    if safe:
        best = min(safe, key=lambda c: (abs(c[0]), c[1]["pc"]))
    else:
        good = [c for c in search if c[1]["pc"] <= 1e-5 and c[1]["miss_km"] >= 0.5]
        if good:
            best = min(good, key=lambda c: (abs(c[0]), c[1]["pc"]))
        else:
            best = min(search, key=lambda c: (c[1]["pc"], -c[1]["miss_km"], abs(c[0])))
    dv, chosen = best
    mod = chosen["mod"]
    res = chosen["res"]
    after_pc = float(chosen["pc"])
    mitigated = after_pc < PC_THRESHOLD
    new_tle = (mod["line1"], mod["line2"])
    plan = {
        "event_id": event["id"],
        "fleet_index": int(fleet_index),
        "fleet_name": catalog.names[fleet_index],
        "other_index": int(other_index),
        "other_name": catalog.names[other_index],
        "burn_time_s": round(burn_time_s, 3),
        "burn_time_jd": burn_jd,
        "lead_time_s": lead_time_s,
        "direction": "prograde" if dv >= 0 else "retrograde",
        "delta_v_m_s": round(dv * 1000.0, 5),
        "delta_v_km_s": dv,
        "delta_n_rev_day": mod["delta_n_rev_day"],
        "dv_vector_eci_km_s": mod["dv_vector_eci_km_s"],
        "burn_state": {"r_km": mod["r_burn_km"], "v_km_s": mod["v_burn_km_s"], "v_mag_km_s": mod["v_mag_km_s"]},
        "tle_before": {"line1": base_l1, "line2": base_l2},
        "tle_after": {"line1": mod["line1"], "line2": mod["line2"]},
        "before": {
            "tca_s": round(float((current_res["tca_jd"] - t0_jd) * 86400.0), 3),
            "miss_km": current_res["miss_km"],
            "pc": current_pc,
            "vrel_km_s": current_res["vrel_km_s"],
            "risk": pc_risk_band(current_pc),
        },
        "after": {
            "tca_s": round(float((res["tca_jd"] - t0_jd) * 86400.0), 3),
            "miss_km": res["miss_km"],
            "pc": after_pc,
            "vrel_km_s": res["vrel_km_s"],
            "risk": pc_risk_band(after_pc),
        },
        "mitigated": bool(mitigated),
        "status": "planned" if mitigated else "failed",
        "search_candidates": len(search),
        "verified": False,
    }
    burn_record = {
        "fleet_index": int(fleet_index),
        "event_id": event["id"],
        "burn_time_jd": burn_jd,
        "burn_time_s": round(burn_time_s, 3),
        "tle_before": {"line1": base_l1, "line2": base_l2},
        "tle_after": {"line1": mod["line1"], "line2": mod["line2"]},
        "delta_v_m_s": round(dv * 1000.0, 5),
    }
    return plan, new_tle, burn_record


def _fleet_state_at(fleet_def: dict, jd_full: float) -> tuple[np.ndarray, np.ndarray] | None:
    """Propagate a fleet satellite with its piecewise burn history."""
    burns = fleet_def["burns"]
    if not burns:
        return _try_state(fleet_def["original_sat"], jd_full)
    times = fleet_def["burn_times_jd"]
    idx = bisect.bisect_right(times, jd_full) - 1
    sat = burns[idx]["after_sat"] if idx >= 0 else fleet_def["original_sat"]
    return _try_state(sat, jd_full)


def _verify_chunk(args: tuple[int, int, int, float]) -> dict:
    chunk_idx, start_step, end_step, t0_jd = args
    cat = _VERIFY_CATALOG
    fleet_defs = _VERIFY_FLEET_DEFS
    params = _VERIFY_PARAMS
    assert cat is not None and fleet_defs is not None and params is not None
    dt_s = params["dt_s"]
    spatial_km = params["spatial_km"]
    radius_km = params["event_radius_km"] + params["collect_margin_km"]
    min_v = params["min_rel_speed_km_s"]
    fleet_indices = [int(k) for k in fleet_defs.keys()]
    out_f: list[np.ndarray] = []
    out_o: list[np.ndarray] = []
    out_t: list[np.ndarray] = []
    out_d: list[np.ndarray] = []
    out_v: list[np.ndarray] = []
    batch = 32
    steps = 0
    for bs in range(start_step, end_step, batch):
        be = min(end_step, bs + batch)
        times = t0_jd + np.arange(bs, be, dtype=float) * dt_s / 86400.0
        jd = np.floor(times)
        fr = times - jd
        e, r, v = cat.sat_array.sgp4(jd, fr)
        r = np.transpose(r, (1, 0, 2))
        v = np.transpose(v, (1, 0, 2))
        e = np.transpose(e, (1, 0))
        for k in range(be - bs):
            step_index = bs + k
            t_abs = float(times[k])
            t_offset = step_index * dt_s
            valid = e[k] == 0
            if np.all(valid):
                pos = np.ascontiguousarray(r[k])
                vel = np.ascontiguousarray(v[k])
                idx_map = None
            else:
                idx_map = np.flatnonzero(valid)
                pos = np.ascontiguousarray(r[k][valid])
                vel = np.ascontiguousarray(v[k][valid])
            if len(pos) < 1:
                steps += 1
                continue
            tree = cKDTree(pos)
            # Maneuvered fleet states at this epoch.
            fpos_list = []
            fvel_list = []
            fidx_list = []
            for fi in fleet_indices:
                st = _fleet_state_at(fleet_defs[fi], t_abs)
                if st is None:
                    continue
                fpos_list.append(st[0])
                fvel_list.append(st[1])
                fidx_list.append(fi)
            if not fpos_list:
                steps += 1
                continue
            fpos = np.asarray(fpos_list)
            fvel = np.asarray(fvel_list)
            balls = tree.query_ball_point(fpos, r=spatial_km)
            for local_i, neighbors in enumerate(balls):
                if not neighbors:
                    continue
                nb = np.asarray(neighbors, dtype=np.int64)
                if idx_map is not None:
                    nb = idx_map[nb]
                if nb.size == 0:
                    continue
                dr = pos[neighbors] - fpos[local_i]
                dv = vel[neighbors] - fvel[local_i]
                vv = np.einsum("ij,ij->i", dv, dv)
                good = vv > (min_v * min_v)
                if not np.any(good):
                    continue
                nb = nb[good]
                dr = dr[good]
                dv = dv[good]
                vv = vv[good]
                half = 0.5 * dt_s
                tau = np.clip(-np.einsum("ij,ij->i", dr, dv) / vv, -half, half)
                d2 = np.einsum("ij,ij->i", dr + dv * tau[:, None], dr + dv * tau[:, None])
                mask = d2 < radius_km * radius_km
                if not np.any(mask):
                    continue
                fi = int(fidx_list[local_i])
                out_f.append(np.full(int(np.count_nonzero(mask)), fi, dtype=np.int32))
                out_o.append(nb[mask].astype(np.int32))
                out_t.append((t_offset + tau[mask]).astype(np.float64))
                out_d.append(np.sqrt(d2[mask]).astype(np.float32))
                out_v.append(np.sqrt(vv[mask]).astype(np.float32))
            steps += 1
    if out_f:
        arrays = (
            np.concatenate(out_f),
            np.concatenate(out_o),
            np.concatenate(out_t),
            np.concatenate(out_d),
            np.concatenate(out_v),
        )
    else:
        empty = np.array([])
        arrays = (empty.astype(np.int32), empty.astype(np.int32), empty, empty.astype(np.float32), empty.astype(np.float32))
    return {"chunk": chunk_idx, "steps": steps, "arrays": arrays}


def _cluster_fleet_hits(arrays: tuple[np.ndarray, ...], n_other: int) -> list[tuple[int, int, float, float, float]]:
    f, o, t, d, v = arrays
    if len(f) == 0:
        return []
    key = f.astype(np.int64) * n_other + o.astype(np.int64)
    order = np.lexsort((t, key))
    key, f, o, t, d, v = key[order], f[order], o[order], t[order], d[order], v[order]
    out = []
    start = 0
    n = len(key)
    while start < n:
        end = start + 1
        last_t = t[start]
        while end < n and key[end] == key[start] and (t[end] - last_t) <= 45.0:
            last_t = t[end]
            end += 1
        sl = slice(start, end)
        best = start + int(np.argmin(d[sl]))
        if float(t[end - 1] - t[start]) <= 400.0:
            out.append((int(f[best]), int(o[best]), float(t[best]), float(d[best]), float(v[best])))
        start = end
    return out


def screen_trajectories(
    catalog: Catalog,
    t0_jd: float,
    trajectories: dict[int, dict],
    *,
    workers: int | None = None,
    progress_cb: Callable[[dict], None] | None = None,
    dt_s: float = 15.0,
    spatial_km: float = 140.0,
    days: int = 7,
    event_radius_km: float = 1.5,
    collect_margin_km: float = 0.5,
) -> dict:
    """Screen arbitrary piecewise-SGP4 fleet trajectories against the catalogue."""
    global _VERIFY_CATALOG, _VERIFY_FLEET_DEFS, _VERIFY_PARAMS, _VERIFY_T0
    workers = max(1, int(workers if workers is not None else DEFAULT_WORKERS))
    params = {
        "dt_s": dt_s,
        "spatial_km": spatial_km,
        "event_radius_km": event_radius_km,
        "collect_margin_km": collect_margin_km,
        "min_rel_speed_km_s": 0.01,
    }
    n_steps = int(round(days * 86400.0 / dt_s))
    chunk_steps = 240
    chunks = [(ci, s, min(n_steps, s + chunk_steps), t0_jd) for ci, s in enumerate(range(0, n_steps, chunk_steps))]
    _VERIFY_CATALOG = catalog
    _VERIFY_FLEET_DEFS = trajectories
    _VERIFY_PARAMS = params
    _VERIFY_T0 = t0_jd
    t_start = time.time()
    results: list[dict] = []
    completed = 0
    hits = 0

    def report(stage: str, extra: dict | None = None):
        if progress_cb:
            payload = {
                "stage": stage,
                "completed_steps": completed,
                "total_steps": n_steps,
                "progress": completed / max(1, n_steps),
                "hits": hits,
                "elapsed_s": time.time() - t_start,
                "workers": workers,
                "rescreen": True,
            }
            if extra:
                payload.update(extra)
            progress_cb(payload)

    report("rescreen_start")
    if workers == 1:
        for ch in chunks:
            res = _verify_chunk(ch)
            results.append(res)
            completed += res["steps"]
            hits += len(res["arrays"][0])
            if len(results) % 4 == 0 or completed >= n_steps:
                report("rescreen_coarse")
    else:
        ctx = mp.get_context("fork")
        with ctx.Pool(processes=workers) as pool:
            for res in pool.imap_unordered(_verify_chunk, chunks, chunksize=1):
                results.append(res)
                completed += res["steps"]
                hits += len(res["arrays"][0])
                if len(results) % 4 == 0 or completed >= n_steps:
                    report("rescreen_coarse")
    if results:
        arrays = tuple(np.concatenate([r["arrays"][k] for r in results]) for k in range(5))
    else:
        empty = np.array([])
        arrays = (empty.astype(np.int32), empty.astype(np.int32), empty, empty.astype(np.float32), empty.astype(np.float32))
    report("rescreen_cluster", {"hits": len(arrays[0])})
    clusters = _cluster_fleet_hits(arrays, len(catalog))
    report("rescreen_refine", {"clusters": len(clusters)})

    all_events: list[dict] = []
    for idx, (vid, oi, t_est, _, _) in enumerate(clusters):
        t_approx = t0_jd + t_est / 86400.0
        fdef = trajectories[vid]
        burns = fdef["burns"]
        times = fdef["burn_times_jd"]
        bi = bisect.bisect_right(times, t_approx) - 1
        fleet_sat = burns[bi]["after_sat"] if bi >= 0 else fdef["original_sat"]
        res = _minimize_pair(fleet_sat, catalog.sats[oi], t_approx, window_s=20.0, coarse_step_s=2.0)
        if res is None:
            continue
        epoch_jd = float(fdef["epoch_jd"]) if "epoch_jd" in fdef else tle_epoch_jd(catalog.line1s[vid])
        pc = _pc_for_custom(catalog, vid, oi, epoch_jd, res)
        miss = res["miss_km"]
        vrel = res["vrel_km_s"]
        if vrel < 0.01:
            continue
        if miss > event_radius_km * 1.01:
            continue
        if pc < 1e-7 and miss > 5.0:
            continue
        tca_s = float((res["tca_jd"] - t0_jd) * 86400.0)
        ni = int(catalog.objects[int(fdef.get("catalog_index", vid))]["norad_id"])
        no = int(catalog.objects[oi]["norad_id"])
        ev = {
            "id": _event_id(ni, no, tca_s),
            "fleet_index": int(vid),
            "other_index": int(oi),
            "tca_s": round(tca_s, 3),
            "miss_km": round(miss, 6),
            "vrel_km_s": round(vrel, 5),
            "pc": pc,
            "risk": pc_risk_band(pc),
        }
        all_events.append(ev)
        if progress_cb and (idx % 1000 == 0 or idx == len(clusters) - 1):
            progress_cb(
                {
                    "stage": "rescreen_refine",
                    "completed_steps": n_steps,
                    "total_steps": n_steps,
                    "progress": 0.85 + 0.15 * ((idx + 1) / max(1, len(clusters))),
                    "clusters": len(clusters),
                    "refined": idx + 1,
                    "elapsed_s": time.time() - t_start,
                    "workers": workers,
                    "rescreen": True,
                }
            )
    elapsed = time.time() - t_start
    return {
        "elapsed_s": round(elapsed, 3),
        "dt_s": dt_s,
        "spatial_km": spatial_km,
        "days": days,
        "screened_fleet": len(trajectories),
        "catalog_objects": len(catalog),
        "raw_hits": int(len(arrays[0])),
        "clusters": len(clusters),
        "events_after_maneuver": len(all_events),
        "all_events": all_events,
    }


def build_fleet_trajectories(catalog: Catalog, burn_records: list[dict]) -> dict[int, dict]:
    """Build piecewise trajectory definitions for all LYRA satellites."""
    fleet_defs: dict[int, dict] = {}
    for fi in catalog.fleet_indices:
        fi = int(fi)
        fleet_defs[fi] = {
            "original_sat": catalog.sats[fi],
            "burns": [],
            "burn_times_jd": [],
            "catalog_index": fi,
            "epoch_jd": float(catalog.epoch_jd[fi]),
        }
    for rec in sorted(burn_records, key=lambda r: r["burn_time_jd"]):
        fi = int(rec["fleet_index"])
        after_sat = tle_to_satrec(rec["tle_after"]["line1"], rec["tle_after"]["line2"])
        fleet_defs[fi]["burns"].append({"after_sat": after_sat, "burn_time_jd": rec["burn_time_jd"], "event_id": rec["event_id"]})
        fleet_defs[fi]["burn_times_jd"].append(rec["burn_time_jd"])
    return fleet_defs


def verify_fleet_burns(
    catalog: Catalog,
    t0_jd: float,
    burn_records: list[dict],
    baseline_events: list[dict],
    *,
    workers: int | None = None,
    progress_cb: Callable[[dict], None] | None = None,
    dt_s: float = 15.0,
    spatial_km: float = 140.0,
    days: int = 7,
) -> dict:
    """Re-screen all maneuvered LYRA satellites against the full catalogue."""
    fleet_defs = build_fleet_trajectories(catalog, burn_records)
    screened = screen_trajectories(
        catalog,
        t0_jd,
        fleet_defs,
        workers=workers,
        progress_cb=progress_cb,
        dt_s=dt_s,
        spatial_km=spatial_km,
        days=days,
        event_radius_km=1.5,
    )
    # Match each event against baseline events for the same fleet object.
    baseline_by_fleet: dict[int, list[dict]] = {}
    for base in baseline_events:
        if not base.get("fleet"):
            continue
        i, j = int(base["i"]), int(base["j"])
        fi = i if bool(catalog.objects[i].get("fleet")) else j
        baseline_by_fleet.setdefault(fi, []).append(base)
    new_events: list[dict] = []
    for ev in screened["all_events"]:
        fi = int(ev["fleet_index"])
        oi = int(ev["other_index"])
        matched = False
        for base in baseline_by_fleet.get(fi, []):
            if {int(base["i"]), int(base["j"])} != {fi, oi}:
                continue
            if abs(float(base["tca_s"]) - float(ev["tca_s"])) <= 150.0:
                matched = True
                break
        if not matched and (ev["miss_km"] <= 1.0 or ev["pc"] >= PC_THRESHOLD):
            new_events.append(ev)
    high_risk_new = [e for e in new_events if e["pc"] >= PC_THRESHOLD]
    return {
        "elapsed_s": screened["elapsed_s"],
        "dt_s": dt_s,
        "spatial_km": spatial_km,
        "days": days,
        "screened_fleet": screened["screened_fleet"],
        "catalog_objects": screened["catalog_objects"],
        "raw_hits": screened["raw_hits"],
        "clusters": screened["clusters"],
        "events_after_maneuver": screened["events_after_maneuver"],
        "new_conjunctions": new_events,
        "new_high_risk_conjunctions": high_risk_new,
        "no_new_conjunctions": len(new_events) == 0,
        "no_new_high_risk_conjunctions": len(high_risk_new) == 0,
        "all_events": screened["all_events"],
    }



def enumerate_event_candidates(
    catalog: Catalog,
    event: dict,
    base_tles: dict[int, tuple[str, str]],
    t0_jd: float,
    *,
    lead_time_s: float = BURN_LEAD_TIME_S,
) -> dict:
    """Evaluate all feasible tangential burns for an event and return safe ones."""
    i, j = int(event["i"]), int(event["j"])
    fleet_i = bool(catalog.objects[i].get("fleet"))
    fleet_j = bool(catalog.objects[j].get("fleet"))
    if fleet_i:
        fleet_index, other_index = i, j
    elif fleet_j:
        fleet_index, other_index = j, i
    else:
        raise ValueError("event does not involve the LYRA fleet")
    base_l1, base_l2 = base_tles.get(fleet_index, (catalog.line1s[fleet_index], catalog.line2s[fleet_index]))
    base_sat = tle_to_satrec(base_l1, base_l2)
    base_epoch_jd = tle_epoch_jd(base_l1)
    tca_s = float(event["tca_s"])
    burn_time_s = tca_s - lead_time_s
    burn_jd = t0_jd + burn_time_s / 86400.0
    other_sat = catalog.sats[other_index]
    current_res = _minimize_pair(base_sat, other_sat, t0_jd + tca_s / 86400.0, window_s=120.0)
    if current_res is None:
        raise ValueError("could not propagate current trajectory for event")
    current_pc = _pc_for_custom(catalog, fleet_index, other_index, base_epoch_jd, current_res)
    if burn_jd <= t0_jd + 60.0 / 86400.0:
        burn_time_s = max(60.0, tca_s - 300.0)
        burn_jd = t0_jd + burn_time_s / 86400.0
    r_b, v_b = _state(base_sat, burn_jd)
    v_mag = float(np.linalg.norm(v_b))
    t_hat = v_b / v_mag
    r_rel = current_res["r_rel"]
    s_along = float(np.dot(r_rel, t_hat))
    dt_burn = (current_res["tca_jd"] - burn_jd) * 86400.0
    target_miss_km = max(BURN_TARGET_MISS_KM, float(event.get("miss_km", 0.0)) * 4.0)
    sign_shift = -1.0 if s_along >= 0 else 1.0
    desired_shift = sign_shift * target_miss_km - s_along
    dv_guess = float(np.clip(-desired_shift / max(3.0 * dt_burn, 1.0), -BURN_MAX_DV_KM_S, BURN_MAX_DV_KM_S))
    guess_mag = abs(dv_guess)
    extra = [dv_guess]
    for factor in (0.6, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 2.0):
        extra.append(math.copysign(max(BURN_MIN_DV_KM_S, guess_mag * factor), dv_guess if dv_guess != 0 else 1.0))
    for mag in _dv_candidates():
        for sign in (1.0, -1.0):
            extra.append(sign * mag)
    seen = set()
    search: list[dict] = []
    for dv in extra:
        if abs(dv) < BURN_MIN_DV_KM_S or abs(dv) > BURN_MAX_DV_KM_S:
            continue
        key = round(dv * 1e7)
        if key in seen:
            continue
        seen.add(key)
        try:
            mod = apply_tangential_burn(line1=base_l1, line2=base_l2, burn_jd=burn_jd, delta_v_t_km_s=dv)
        except Exception:
            continue
        res = _minimize_pair(mod["satrec"], other_sat, current_res["tca_jd"], window_s=200.0, coarse_step_s=5.0)
        if res is None:
            continue
        pc = _pc_for_custom(catalog, fleet_index, other_index, base_epoch_jd, res)
        search.append(
            {
                "dv": dv,
                "mod": mod,
                "res": res,
                "pc": pc,
                "miss_km": res["miss_km"],
                "tca_jd": res["tca_jd"],
                "vrel_km_s": res["vrel_km_s"],
            }
        )
    safe = [c for c in search if c["pc"] <= 1e-6 and c["miss_km"] >= 1.0]
    if not safe:
        safe = [c for c in search if c["pc"] <= 1e-5 and c["miss_km"] >= 0.5]
    if not safe:
        safe = [c for c in search if c["pc"] < PC_THRESHOLD]
    safe.sort(key=lambda c: abs(c["dv"]))
    return {
        "fleet_index": int(fleet_index),
        "other_index": int(other_index),
        "base_l1": base_l1,
        "base_l2": base_l2,
        "base_epoch_jd": base_epoch_jd,
        "burn_time_s": burn_time_s,
        "burn_jd": burn_jd,
        "lead_time_s": lead_time_s,
        "t0_jd": t0_jd,
        "current_res": current_res,
        "current_pc": current_pc,
        "candidates": safe,
    }


def plan_from_candidate(catalog: Catalog, event: dict, ctx: dict, cand: dict) -> tuple[dict, tuple[str, str], dict]:
    fleet_index = int(ctx["fleet_index"])
    other_index = int(ctx["other_index"])
    base_l1, base_l2 = ctx["base_l1"], ctx["base_l2"]
    burn_jd = float(ctx["burn_jd"])
    burn_time_s = float(ctx["burn_time_s"])
    dv = float(cand["dv"])
    mod = cand["mod"]
    res = cand["res"]
    after_pc = float(cand["pc"])
    current_res = ctx["current_res"]
    current_pc = float(ctx["current_pc"])
    mitigated = after_pc < PC_THRESHOLD
    plan = {
        "event_id": event["id"],
        "fleet_index": fleet_index,
        "fleet_name": catalog.names[fleet_index],
        "other_index": other_index,
        "other_name": catalog.names[other_index],
        "burn_time_s": round(burn_time_s, 3),
        "burn_time_jd": burn_jd,
        "lead_time_s": float(ctx["lead_time_s"]),
        "direction": "prograde" if dv >= 0 else "retrograde",
        "delta_v_m_s": round(dv * 1000.0, 5),
        "delta_v_km_s": dv,
        "delta_n_rev_day": mod["delta_n_rev_day"],
        "dv_vector_eci_km_s": mod["dv_vector_eci_km_s"],
        "burn_state": {"r_km": mod["r_burn_km"], "v_km_s": mod["v_burn_km_s"], "v_mag_km_s": mod["v_mag_km_s"]},
        "tle_before": {"line1": base_l1, "line2": base_l2},
        "tle_after": {"line1": mod["line1"], "line2": mod["line2"]},
        "before": {
            "tca_s": round(float((current_res["tca_jd"] - ctx["t0_jd"]) * 86400.0), 3),
            "miss_km": current_res["miss_km"],
            "pc": current_pc,
            "vrel_km_s": current_res["vrel_km_s"],
            "risk": pc_risk_band(current_pc),
        },
        "after": {
            "tca_s": round(float((res["tca_jd"] - ctx["t0_jd"]) * 86400.0), 3),
            "miss_km": res["miss_km"],
            "pc": after_pc,
            "vrel_km_s": res["vrel_km_s"],
            "risk": pc_risk_band(after_pc),
        },
        "mitigated": bool(mitigated),
        "status": "planned" if mitigated else "failed",
        "search_candidates": len(ctx["candidates"]),
        "verified": False,
    }
    burn_record = {
        "fleet_index": fleet_index,
        "event_id": event["id"],
        "burn_time_jd": burn_jd,
        "burn_time_s": round(burn_time_s, 3),
        "tle_before": {"line1": base_l1, "line2": base_l2},
        "tle_after": {"line1": mod["line1"], "line2": mod["line2"]},
        "delta_v_m_s": round(dv * 1000.0, 5),
    }
    return plan, (mod["line1"], mod["line2"]), burn_record


def plan_all_burns(
    catalog: Catalog,
    t0_jd: float,
    events: list[dict],
    *,
    lead_time_s: float = BURN_LEAD_TIME_S,
    progress_cb: Callable[[dict], None] | None = None,
) -> dict:
    """Plan burns for every fleet event above threshold in chronological order."""
    fleet_events = [e for e in events if e.get("requires_maneuver")]
    fleet_events.sort(key=lambda e: float(e["tca_s"]))
    base_tles: dict[int, tuple[str, str]] = {}
    plans: dict[str, dict] = {}
    burn_records: list[dict] = []
    for idx, ev in enumerate(fleet_events):
        try:
            plan, new_tle, rec = plan_event_burn(catalog, ev, base_tles, t0_jd, lead_time_s=lead_time_s)
            base_tles[int(plan["fleet_index"])] = new_tle
            plans[ev["id"]] = plan
            if rec is not None:
                burn_records.append(rec)
        except Exception as exc:  # keep planning other events
            plans[ev["id"]] = {
                "event_id": ev["id"],
                "status": "failed",
                "error": str(exc),
                "verified": False,
                "mitigated": False,
            }
        if progress_cb:
            progress_cb({"stage": "burn_plan", "done": idx + 1, "total": len(fleet_events), "event_id": ev["id"]})
    return {
        "plans": plans,
        "burn_records": burn_records,
        "fleet_events_total": len(fleet_events),
    }


def build_burn_cache(
    catalog: Catalog,
    t0_jd: float,
    events: list[dict],
    *,
    workers: int | None = None,
    progress_cb: Callable[[dict], None] | None = None,
    lead_time_s: float = BURN_LEAD_TIME_S,
    verify: bool = True,
) -> dict:
    planned = plan_all_burns(catalog, t0_jd, events, lead_time_s=lead_time_s, progress_cb=progress_cb)
    plans = planned["plans"]
    burn_records = planned["burn_records"]
    verification = None
    if verify and burn_records:
        verification = verify_fleet_burns(
            catalog,
            t0_jd,
            burn_records,
            events,
            workers=workers,
            progress_cb=progress_cb,
        )
        # Attach per-event verification verdicts.
        for ev in events:
            eid = ev["id"]
            plan = plans.get(eid)
            if not plan:
                continue
            fi = int(plan.get("fleet_index", -1))
            oi = int(plan.get("other_index", -1))
            after = plan.get("after") or {}
            after_tca = float(after.get("tca_s", 0.0))
            matched = None
            for re_ev in verification["all_events"]:
                if re_ev["fleet_index"] == fi and re_ev["other_index"] == oi and abs(re_ev["tca_s"] - after_tca) <= 180.0:
                    matched = re_ev
                    break
            new_for_sat = [
                e for e in verification["new_conjunctions"] if e["fleet_index"] == fi
            ]
            after_metrics = plan.get("after") or {}
            mitigated_ok = float(after_metrics.get("pc", 1.0)) < PC_THRESHOLD and float(after_metrics.get("miss_km", 0.0)) > 0.5
            plan["verification"] = {
                "original_event_after": matched,
                "mitigated": bool(mitigated_ok),
                "new_conjunctions_for_fleet_sat": new_for_sat,
                "no_new_conjunctions": len(new_for_sat) == 0,
            }
            if plan.get("status") == "cleared_by_prior_burn":
                plan["verification"]["cleared_by_prior_burn"] = True
            plan["verified"] = bool(plan.get("mitigated") and plan["verification"]["mitigated"] and len(new_for_sat) == 0)
            plan["status"] = "verified" if plan["verified"] else ("cleared_by_prior_burn" if plan.get("status") == "cleared_by_prior_burn" else ("mitigated" if plan.get("mitigated") else "failed"))
        verification["plans_verified"] = sum(1 for p in plans.values() if p.get("verified"))
        verification["plans_total"] = len(plans)
    payload = {
        "version": 2,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "t0_jd": t0_jd,
        "lead_time_s": lead_time_s,
        "plans": plans,
        "burn_records": burn_records,
        "verification": verification,
    }
    return payload


def save_burn_cache(payload: dict, path: Path | str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    tmp.replace(path)


def load_burn_cache(path: Path | str) -> dict | None:
    path = Path(path)
    if not path.exists():
        return None
    with open(path, "r") as fh:
        return json.load(fh)
