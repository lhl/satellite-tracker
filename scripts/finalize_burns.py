#!/usr/bin/env python3
"""Apply optimized burn selections, re-verify the fleet and save burn cache."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import burn  # noqa: E402
from app.catalog import Catalog  # noqa: E402
from app.config import BURN_CACHE_PATH, PC_THRESHOLD, SCREENING_CACHE_PATH  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--optimization", default=str(ROOT / "data" / "burn_optimization.json"))
    parser.add_argument("--output", default=str(BURN_CACHE_PATH))
    args = parser.parse_args()

    cat = Catalog.load()
    t0 = float(cat.summary["t0_jd"])
    screen_cache = json.load(open(SCREENING_CACHE_PATH))
    events = screen_cache["events"]
    opt = json.load(open(args.optimization))
    selections = {int(k): v for k, v in opt.get("selections", {}).items()}

    req = sorted([e for e in events if e.get("requires_maneuver")], key=lambda e: float(e["tca_s"]))
    base_tles: dict[int, tuple[str, str]] = {}
    plans: dict[str, dict] = {}
    burn_records: list[dict] = []
    print(f"Building {len(req)} plans ({len(selections)} optimized)...", flush=True)
    for ev in req:
        i, j = int(ev["i"]), int(ev["j"])
        fi = i if bool(cat.objects[i].get("fleet")) else j
        sel = selections.get(fi)
        if sel and sel.get("event_id") == ev["id"]:
            ctx = burn.enumerate_event_candidates(cat, ev, base_tles, t0)
            target_dv = float(sel["dv"])
            cand = min(ctx["candidates"], key=lambda c: abs(c["dv"] - target_dv))
            if abs(cand["dv"] - target_dv) > 1e-6:
                raise SystemExit(f"candidate for {ev['id']} dv={target_dv} not found")
            plan, new_tle, rec = burn.plan_from_candidate(cat, ev, ctx, cand)
            plan["optimized"] = True
            plan["optimization_zero_new"] = bool(sel.get("zero_new"))
        else:
            plan, new_tle, rec = burn.plan_event_burn(cat, ev, base_tles, t0)
        base_tles[int(plan["fleet_index"])] = new_tle
        plans[ev["id"]] = plan
        if rec is not None:
            burn_records.append(rec)

    last = 0.0

    def progress(p: dict) -> None:
        nonlocal last
        now = time.time()
        if now - last < 5.0:
            return
        last = now
        print(
            f"[{p.get('stage')}] {p.get('progress', 0) * 100:5.1f}% steps={p.get('completed_steps', 0)}/{p.get('total_steps', 0)}"
            f" hits={p.get('hits', 0)} clusters={p.get('clusters', 0)} elapsed={p.get('elapsed_s', 0):.1f}s",
            flush=True,
        )

    verification = burn.verify_fleet_burns(
        cat, t0, burn_records, events, workers=args.workers, progress_cb=progress
    )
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
        new_for_sat = [e for e in verification["new_conjunctions"] if e["fleet_index"] == fi]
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
        plan["status"] = (
            "verified"
            if plan["verified"]
            else ("cleared_by_prior_burn" if plan.get("status") == "cleared_by_prior_burn" else ("mitigated" if plan.get("mitigated") else "failed"))
        )
    verification["plans_verified"] = sum(1 for p in plans.values() if p.get("verified"))
    verification["plans_total"] = len(plans)
    payload = {
        "version": 3,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "t0_jd": t0,
        "t0_iso": cat.summary.get("t0"),
        "lead_time_s": burn.BURN_LEAD_TIME_S,
        "plans": plans,
        "burn_records": burn_records,
        "verification": verification,
    }
    burn.save_burn_cache(payload, args.output)
    print(
        json.dumps(
            {
                "plans": len(plans),
                "burn_records": len(burn_records),
                "verified": verification["plans_verified"],
                "no_new_conjunctions": verification["no_new_conjunctions"],
                "no_new_high_risk": verification["no_new_high_risk_conjunctions"],
                "new_conjunctions": len(verification["new_conjunctions"]),
                "new_high_risk": len(verification["new_high_risk_conjunctions"]),
                "rescreen_elapsed_s": verification["elapsed_s"],
                "output": args.output,
            },
            indent=2,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
