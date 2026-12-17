"""Control-room state: catalogue, screening cache, events, burns and geometry."""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from .burn import (
    apply_tangential_burn,
    _minimize_pair,
    _pc_for_custom,
)
from .catalog import Catalog, ecef_to_geodetic, eci_to_ecef
from .config import (
    BURN_CACHE_PATH,
    BURN_LEAD_TIME_S,
    FLEET_EVENT_RADIUS_KM,
    PC_THRESHOLD,
    SCREENING_CACHE_PATH,
)
from .pc import b_plane_basis, combined_covariance_km2, hard_body_radius_km, pc_risk_band
from .screening import _covariance_for_pair, _hbr_for_pair
from .tle import datetime_from_jd, modify_tle_mean_motion, tle_epoch_jd, tle_to_satrec


def iso_from_jd(jd_full: float) -> str:
    return datetime_from_jd(jd_full).isoformat().replace("+00:00", "Z")


class ControlRoom:
    def __init__(self) -> None:
        self.catalog = Catalog.load()
        self.t0_jd = float(self.catalog.summary["t0_jd"])
        self.t0_iso = self.catalog.summary.get("t0", "")
        self.days = int(self.catalog.summary.get("window_days", 7))
        self.window_s = float(self.days * 86400)

        self.screening_cache = self._load_json(SCREENING_CACHE_PATH, {}) or {}
        self.burn_cache = self._load_json(BURN_CACHE_PATH, {}) or {}
        self.events: list[dict] = list(self.screening_cache.get("events", []))
        self.events_by_id: dict[str, dict] = {e["id"]: e for e in self.events}
        self.timeline = self.screening_cache.get("timeline", {})
        self.screen_stats = self.screening_cache.get("stats", {})
        self.plans: dict[str, dict] = self.burn_cache.get("plans", {})
        self.verification = self.burn_cache.get("verification") or {}
        self.screen_meta = {
            "generated_at": self.screening_cache.get("generated_at"),
            "elapsed_s": self.screening_cache.get("elapsed_s"),
            "raw_hits": self.screening_cache.get("raw_hits"),
            "candidate_clusters": self.screening_cache.get("candidate_clusters"),
            "params": self.screening_cache.get("params", {}),
            "days": self.screening_cache.get("days", self.days),
        }
        self.burn_meta = {
            "generated_at": self.burn_cache.get("generated_at"),
            "lead_time_s": self.burn_cache.get("lead_time_s", BURN_LEAD_TIME_S),
            "plans": len(self.plans),
            "burn_records": len(self.burn_cache.get("burn_records", [])),
            "verified": self.verification.get("plans_verified"),
            "plans_total": self.verification.get("plans_total"),
            "no_new_conjunctions": self.verification.get("no_new_conjunctions"),
            "new_conjunctions": len(self.verification.get("new_conjunctions", [])),
            "rescreen_elapsed_s": self.verification.get("elapsed_s"),
            "rescreen_dt_s": self.verification.get("dt_s"),
            "rescreen_spatial_km": self.verification.get("spatial_km"),
        }

    @staticmethod
    def _load_json(path: Path, default: Any) -> Any:
        try:
            if Path(path).exists():
                with open(path, "r") as fh:
                    return json.load(fh)
        except Exception:
            pass
        return default

    # ------------------------------------------------------------------ basics
    def now_offset_s(self) -> float:
        now = datetime.now(timezone.utc)
        now_jd = now.timestamp() / 86400.0 + 2440587.5
        off = (now_jd - self.t0_jd) * 86400.0
        return max(0.0, min(self.window_s, off))

    def offset_to_iso(self, t_s: float) -> str:
        return iso_from_jd(self.t0_jd + t_s / 86400.0)

    def object_public(self, index: int) -> dict:
        return self.catalog.object_public(index)

    def event_summary(self, ev: dict) -> dict:
        i, j = int(ev["i"]), int(ev["j"])
        plan = self.plans.get(ev["id"])
        pc = float(ev.get("pc", 0.0))
        out = {
            "id": ev["id"],
            "tca_s": float(ev["tca_s"]),
            "tca_iso": self.offset_to_iso(float(ev["tca_s"])),
            "miss_km": float(ev["miss_km"]),
            "miss_m": round(float(ev["miss_km"]) * 1000.0, 2),
            "vrel_km_s": float(ev.get("vrel_km_s", 0.0)),
            "pc": pc,
            "pc_one_in": None if pc <= 0 else int(round(1.0 / pc)),
            "risk": pc_risk_band(pc),
            "fleet": bool(ev.get("fleet")),
            "requires_maneuver": bool(ev.get("requires_maneuver")),
            "object1": self.catalog.object_public(i),
            "object2": self.catalog.object_public(j),
            "burn": None,
        }
        if plan:
            out["burn"] = {
                "status": plan.get("status"),
                "verified": bool(plan.get("verified")),
                "direction": plan.get("direction"),
                "delta_v_m_s": plan.get("delta_v_m_s"),
                "burn_time_s": plan.get("burn_time_s"),
                "after": plan.get("after"),
                "mitigated": plan.get("mitigated"),
            }
        return out

    # ------------------------------------------------------------------ state
    def snapshot(self) -> dict:
        req = [e for e in self.events if e.get("requires_maneuver")]
        req.sort(key=lambda e: float(e["tca_s"]))
        top = sorted(self.events, key=lambda e: float(e.get("pc", 0.0)), reverse=True)[:120]
        seen = set()
        top_events = []
        for ev in req + top:
            if ev["id"] in seen:
                continue
            seen.add(ev["id"])
            top_events.append(self.event_summary(ev))
        fleet_markers = [self.event_summary(e) for e in req]
        return {
            "type": "snapshot",
            "t0_iso": self.t0_iso,
            "t0_jd": self.t0_jd,
            "window_days": self.days,
            "window_s": self.window_s,
            "server_time_iso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "now_s": self.now_offset_s(),
            "catalog": {
                "summary": self.catalog.summary,
                "fleet": self.catalog.fleet_public(),
                "compact": self.catalog.compact_catalog(),
            },
            "screening": {
                **self.screen_meta,
                "stats": self.screen_stats,
                "events_total": len(self.events),
            },
            "burns": self.burn_meta,
            "thresholds": {
                "pc": PC_THRESHOLD,
                "catalog_event_radius_km": self.screen_stats.get("catalog_event_radius_km", 1.0),
                "fleet_event_radius_km": FLEET_EVENT_RADIUS_KM,
            },
            "timeline": self.timeline,
            "events": top_events,
            "fleet_events": fleet_markers,
            "verification": {
                "no_new_conjunctions": self.verification.get("no_new_conjunctions"),
                "no_new_high_risk_conjunctions": self.verification.get("no_new_high_risk_conjunctions"),
                "plans_verified": self.verification.get("plans_verified"),
                "plans_total": self.verification.get("plans_total"),
                "elapsed_s": self.verification.get("elapsed_s"),
                "dt_s": self.verification.get("dt_s"),
                "spatial_km": self.verification.get("spatial_km"),
                "events_after_maneuver": self.verification.get("events_after_maneuver"),
            },
        }

    # ------------------------------------------------------------------ events
    def query_events(self, params: dict) -> dict:
        limit = max(1, min(int(params.get("limit", 100)), 1000))
        offset = max(0, int(params.get("offset", 0)))
        fleet_only = str(params.get("fleet_only", "")).lower() in ("1", "true", "yes")
        requires = str(params.get("requires_maneuver", "")).lower() in ("1", "true", "yes")
        min_pc = float(params.get("min_pc", 0.0) or 0.0)
        max_miss = params.get("max_miss_km")
        max_miss = float(max_miss) if max_miss not in (None, "") else None
        risk = (params.get("risk") or "").strip().lower()
        q = (params.get("q") or "").strip().lower()
        start_s = params.get("start_s")
        end_s = params.get("end_s")
        start_s = float(start_s) if start_s not in (None, "") else None
        end_s = float(end_s) if end_s not in (None, "") else None
        sort = params.get("sort") or "tca_asc"

        filtered = []
        for ev in self.events:
            if fleet_only and not ev.get("fleet"):
                continue
            if requires and not ev.get("requires_maneuver"):
                continue
            if float(ev.get("pc", 0.0)) < min_pc:
                continue
            if max_miss is not None and float(ev["miss_km"]) > max_miss:
                continue
            if start_s is not None and float(ev["tca_s"]) < start_s:
                continue
            if end_s is not None and float(ev["tca_s"]) > end_s:
                continue
            if risk and pc_risk_band(float(ev.get("pc", 0.0))) != risk:
                continue
            if q:
                i, j = int(ev["i"]), int(ev["j"])
                hay = (self.catalog.names[i] + " " + self.catalog.names[j]).lower()
                if q not in hay:
                    continue
            filtered.append(ev)
        if sort == "pc_desc":
            filtered.sort(key=lambda e: float(e.get("pc", 0.0)), reverse=True)
        elif sort == "miss_asc":
            filtered.sort(key=lambda e: float(e["miss_km"]))
        elif sort == "tca_desc":
            filtered.sort(key=lambda e: float(e["tca_s"]), reverse=True)
        else:
            filtered.sort(key=lambda e: float(e["tca_s"]))
        total = len(filtered)
        page = filtered[offset : offset + limit]
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "events": [self.event_summary(e) for e in page],
        }

    def get_event(self, event_id: str) -> dict | None:
        ev = self.events_by_id.get(event_id)
        if ev is None:
            return None
        summary = self.event_summary(ev)
        i, j = int(ev["i"]), int(ev["j"])
        tca_jd = self.t0_jd + float(ev["tca_s"]) / 86400.0
        e1, r1, v1 = self.catalog.state_with_error(i, tca_jd)
        e2, r2, v2 = self.catalog.state_with_error(j, tca_jd)
        if e1 or e2:
            return summary
        r_rel = r2 - r1
        v_rel = v2 - v1
        miss_km = float(np.linalg.norm(r_rel))
        vrel = float(np.linalg.norm(v_rel))
        B = b_plane_basis(v_rel)
        d_b = B.T @ r_rel
        cov = _covariance_for_pair(self.catalog, i, j, tca_jd, r1, v1, r2, v2)
        C2 = B.T @ cov @ B
        C2 = 0.5 * (C2 + C2.T)
        eigvals, eigvecs = np.linalg.eigh(C2)
        major_idx = int(np.argmax(eigvals))
        major_vec = eigvecs[:, major_idx]
        angle_rad = math.atan2(float(major_vec[1]), float(major_vec[0]))
        hbr = _hbr_for_pair(self.catalog, i, j)
        # Relative track in the encounter frame for the geometry view.
        offsets = np.linspace(-90.0, 90.0, 37)
        track = []
        for off in offsets:
            t = tca_jd + off / 86400.0
            ea, ra, va = self.catalog.state_with_error(i, t)
            eb, rb, vb = self.catalog.state_with_error(j, t)
            if ea or eb:
                continue
            rr = rb - ra
            vh = v_rel / vrel
            track.append(
                {
                    "t_s": round(float(off), 3),
                    "x_km": round(float(np.dot(rr, B[:, 0])), 6),
                    "y_km": round(float(np.dot(rr, B[:, 1])), 6),
                    "z_km": round(float(np.dot(rr, vh)), 6),
                }
            )
        # Orbit arcs around TCA for the globe view.
        orbit_offsets = np.linspace(-3000.0, 3000.0, 81)
        orbit1 = []
        orbit2 = []
        for off in orbit_offsets:
            t = tca_jd + off / 86400.0
            ea, ra, _ = self.catalog.state_with_error(i, t)
            eb, rb, _ = self.catalog.state_with_error(j, t)
            if not ea:
                orbit1.append(eci_to_ecef(ra, t).round(4).tolist())
            if not eb:
                orbit2.append(eci_to_ecef(rb, t).round(4).tolist())
        # ECEF/geodetic positions at TCA for operator context.
        ecef1 = eci_to_ecef(r1, tca_jd)
        ecef2 = eci_to_ecef(r2, tca_jd)
        lat1, lon1, alt1 = ecef_to_geodetic(ecef1)
        lat2, lon2, alt2 = ecef_to_geodetic(ecef2)
        summary["geometry"] = {
            "tca_jd": tca_jd,
            "tca_iso": iso_from_jd(tca_jd),
            "miss_km": miss_km,
            "miss_m": miss_km * 1000.0,
            "vrel_km_s": vrel,
            "r_rel_km": r_rel.tolist(),
            "v_rel_km_s": v_rel.tolist(),
            "b_plane_basis": B.tolist(),
            "b_plane_miss_km": d_b.tolist(),
            "covariance_b_plane_km2": C2.tolist(),
            "sigma_major_m": math.sqrt(max(float(eigvals[1]), 0.0)) * 1000.0,
            "sigma_minor_m": math.sqrt(max(float(eigvals[0]), 0.0)) * 1000.0,
            "cov_angle_rad": angle_rad,
            "hbr_km": hbr,
            "hbr_m": hbr * 1000.0,
            "relative_track": track,
            "object1_orbit_ecef_km": orbit1,
            "object2_orbit_ecef_km": orbit2,
            "tca_ecef_km": ecef1.tolist(),
            "object1_eci_km": r1.tolist(),
            "object1_vel_km_s": v1.tolist(),
            "object2_eci_km": r2.tolist(),
            "object2_vel_km_s": v2.tolist(),
            "object1_geodetic": {"lat": lat1, "lon": lon1, "alt_km": alt1},
            "object2_geodetic": {"lat": lat2, "lon": lon2, "alt_km": alt2},
            "object1_tle": {"line1": self.catalog.line1s[i], "line2": self.catalog.line2s[i]},
            "object2_tle": {"line1": self.catalog.line1s[j], "line2": self.catalog.line2s[j]},
        }
        plan = self.plans.get(event_id)
        if plan:
            summary["burn_plan"] = plan
        return summary

    # ------------------------------------------------------------------ positions
    def positions_binary(self, t_s: float) -> bytes:
        t_s = max(0.0, min(self.window_s, float(t_s)))
        jd_full = self.t0_jd + t_s / 86400.0
        ecef, invalid = self.catalog.positions_ecef(jd_full)
        header = np.array([1.0], dtype="<f4").tobytes()
        tbytes = np.array([t_s], dtype="<f4").tobytes()
        return header + tbytes + ecef.astype("<f4", copy=False).tobytes()

    def positions_at(self, t_s: float) -> tuple[np.ndarray, int]:
        t_s = max(0.0, min(self.window_s, float(t_s)))
        jd_full = self.t0_jd + t_s / 86400.0
        return self.catalog.positions_ecef(jd_full)

    def position_info(self, index: int, t_s: float) -> dict | None:
        if index < 0 or index >= len(self.catalog):
            return None
        jd_full = self.t0_jd + max(0.0, min(self.window_s, float(t_s))) / 86400.0
        e, r, v = self.catalog.state_with_error(index, jd_full)
        if e:
            return None
        ecef = eci_to_ecef(r, jd_full)
        lat, lon, alt = ecef_to_geodetic(ecef)
        return {
            "index": index,
            "object": self.catalog.object_public(index),
            "t_s": t_s,
            "t_iso": self.offset_to_iso(t_s),
            "ecef_km": ecef.tolist(),
            "eci_km": r.tolist(),
            "geodetic": {"lat": lat, "lon": lon, "alt_km": alt},
            "speed_km_s": float(np.linalg.norm(v)),
        }

    # ------------------------------------------------------------------ burn preview
    def preview_burn(self, event_id: str, direction: str, delta_v_m_s: float, lead_time_s: float | None = None) -> dict:
        ev = self.events_by_id.get(event_id)
        if ev is None:
            raise KeyError(event_id)
        plan = self.plans.get(event_id)
        i, j = int(ev["i"]), int(ev["j"])
        fleet_i = bool(self.catalog.objects[i].get("fleet"))
        fleet_j = bool(self.catalog.objects[j].get("fleet"))
        if not (fleet_i or fleet_j):
            raise ValueError("event does not involve the LYRA fleet")
        fleet_index, other_index = (i, j) if fleet_i else (j, i)
        # Use the pre-burn TLE from the plan if available; otherwise the catalogue TLE.
        base_l1 = self.catalog.line1s[fleet_index]
        base_l2 = self.catalog.line2s[fleet_index]
        if plan and plan.get("tle_before"):
            base_l1 = plan["tle_before"]["line1"]
            base_l2 = plan["tle_before"]["line2"]
        lead = float(lead_time_s if lead_time_s is not None else (plan or {}).get("lead_time_s", BURN_LEAD_TIME_S))
        tca_s = float(ev["tca_s"])
        burn_time_s = tca_s - lead
        burn_jd = self.t0_jd + burn_time_s / 86400.0
        sign = 1.0 if direction.lower() in ("prograde", "auto", "pos", "positive") else -1.0
        if direction.lower() == "auto":
            sign = 1.0 if (plan or {}).get("delta_v_m_s", 1.0) >= 0 else -1.0
        dv = sign * abs(float(delta_v_m_s)) / 1000.0
        base_sat = tle_to_satrec(base_l1, base_l2)
        base_epoch = tle_epoch_jd(base_l1)
        other_sat = self.catalog.sats[other_index]
        current_res = _minimize_pair(base_sat, other_sat, self.t0_jd + tca_s / 86400.0, window_s=120.0)
        if current_res is None:
            raise ValueError("cannot propagate base trajectory")
        current_pc = _pc_for_custom(self.catalog, fleet_index, other_index, base_epoch, current_res)
        mod = apply_tangential_burn(line1=base_l1, line2=base_l2, burn_jd=burn_jd, delta_v_t_km_s=dv)
        res = _minimize_pair(mod["satrec"], other_sat, current_res["tca_jd"], window_s=220.0, coarse_step_s=4.0)
        if res is None:
            raise ValueError("cannot propagate maneuvered trajectory")
        after_pc = _pc_for_custom(self.catalog, fleet_index, other_index, base_epoch, res)
        return {
            "event_id": event_id,
            "fleet_index": fleet_index,
            "other_index": other_index,
            "direction": "prograde" if dv >= 0 else "retrograde",
            "delta_v_m_s": dv * 1000.0,
            "lead_time_s": lead,
            "burn_time_s": burn_time_s,
            "burn_time_iso": self.offset_to_iso(burn_time_s),
            "delta_n_rev_day": mod["delta_n_rev_day"],
            "dv_vector_eci_km_s": mod["dv_vector_eci_km_s"],
            "burn_state": {"r_km": mod["r_burn_km"], "v_km_s": mod["v_burn_km_s"], "v_mag_km_s": mod["v_mag_km_s"]},
            "tle_after": {"line1": mod["line1"], "line2": mod["line2"]},
            "before": {
                "tca_s": float((current_res["tca_jd"] - self.t0_jd) * 86400.0),
                "tca_iso": iso_from_jd(current_res["tca_jd"]),
                "miss_km": current_res["miss_km"],
                "miss_m": current_res["miss_km"] * 1000.0,
                "pc": current_pc,
                "vrel_km_s": current_res["vrel_km_s"],
                "risk": pc_risk_band(current_pc),
            },
            "after": {
                "tca_s": float((res["tca_jd"] - self.t0_jd) * 86400.0),
                "tca_iso": iso_from_jd(res["tca_jd"]),
                "miss_km": res["miss_km"],
                "miss_m": res["miss_km"] * 1000.0,
                "pc": after_pc,
                "vrel_km_s": res["vrel_km_s"],
                "risk": pc_risk_band(after_pc),
            },
            "mitigated": after_pc < PC_THRESHOLD,
            "precomputed_verified_plan": bool(plan and plan.get("verified")),
            "note": "Interactive quick look; full-fleet verification uses the precomputed burn plan or the live re-screen job.",
        }

    def burn_overview(self) -> dict:
        plans = []
        for ev in self.events:
            if not ev.get("requires_maneuver"):
                continue
            p = self.plans.get(ev["id"])
            if not p:
                continue
            plans.append(
                {
                    "event_id": ev["id"],
                    "fleet_name": p.get("fleet_name"),
                    "other_name": p.get("other_name"),
                    "tca_s": ev["tca_s"],
                    "before": p.get("before"),
                    "after": p.get("after"),
                    "direction": p.get("direction"),
                    "delta_v_m_s": p.get("delta_v_m_s"),
                    "burn_time_s": p.get("burn_time_s"),
                    "status": p.get("status"),
                    "verified": p.get("verified"),
                    "mitigated": p.get("mitigated"),
                    "verification": p.get("verification"),
                }
            )
        return {
            "meta": self.burn_meta,
            "verification": {
                k: v
                for k, v in self.verification.items()
                if k not in ("all_events", "new_conjunctions", "new_high_risk_conjunctions")
            },
            "plans": plans,
        }

    def reload(self) -> None:
        self.__init__()
