#!/usr/bin/env python3
"""Search alternative burn candidates so the post-burn fleet creates no new conjunctions.

For fleet satellites whose first-pass burn produced new close approaches, we
build a batch of safe alternative trajectories (all mitigate the original
event) and screen every alternative against the full catalogue in one
multi-process pass.  The selected candidate has zero new conjunctions and the
smallest delta-v.
"""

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
from app.config import BURN_CACHE_PATH, SCREENING_CACHE_PATH, PC_THRESHOLD  # noqa: E402


def pick_diverse(candidates: list[dict], limit: int) -> list[dict]:
    if len(candidates) <= limit:
        return candidates
    # Keep the smallest burns and sample across the rest of the safe set.
    head = candidates[: min(8, limit)]
    rest = candidates[len(head):]
    need = limit - len(head)
    if need <= 0:
        return head
    step = max(1, len(rest) / need)
    picked = []
    for k in range(need):
        idx = min(len(rest) - 1, int(k * step))
        picked.append(rest[idx])
    out = []
    seen = set()
    for c in head + picked:
        key = round(c["dv"] * 1e7)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--candidates-per-sat", type=int, default=24)
    parser.add_argument("--output", default=str(ROOT / "data" / "burn_optimization.json"))
    parser.add_argument("--only", default="", help="comma-separated fleet indices to optimise")
    args = parser.parse_args()

    cat = Catalog.load()
    t0 = float(cat.summary["t0_jd"])
    screen_cache = json.load(open(SCREENING_CACHE_PATH))
    events = screen_cache["events"]
    burn_cache = json.load(open(BURN_CACHE_PATH))
    verification = burn_cache.get("verification") or {}
    new_events = verification.get("new_conjunctions", [])
    plans = burn_cache["plans"]

    problematic = sorted({int(e["fleet_index"]) for e in new_events})
    # Also include any fleet sat whose plan is unverified for another reason.
    for eid, plan in plans.items():
        if plan.get("fleet_index") is not None and not plan.get("verified"):
            if plan.get("status") == "cleared_by_prior_burn":
                continue
            problematic.append(int(plan["fleet_index"]))
    problematic = sorted(set(problematic))
    if args.only:
        only = {int(x) for x in args.only.split(",") if x.strip()}
        problematic = [p for p in problematic if p in only]
    print(f"Optimising {len(problematic)} fleet satellites: {[cat.names[p] for p in problematic]}", flush=True)

    req_by_fleet: dict[int, dict] = {}
    for ev in events:
        if not ev.get("requires_maneuver"):
            continue
        i, j = int(ev["i"]), int(ev["j"])
        fi = i if bool(cat.objects[i].get("fleet")) else j
        req_by_fleet.setdefault(fi, []).append(ev)

    trajectories: dict[int, dict] = {}
    meta: dict[int, dict] = {}
    for fi in problematic:
        evs = req_by_fleet.get(fi, [])
        # Use the first high-risk event for this satellite (all problematic sats
        # except LYRA-18 have one; LYRA-18 is handled by prior-burn clearing).
        if not evs:
            continue
        ev = evs[0]
        ctx = burn.enumerate_event_candidates(cat, ev, {}, t0)
        picked = pick_diverse(ctx["candidates"], args.candidates_per_sat)
        for slot, cand in enumerate(picked):
            vid = 100000 + fi * 1000 + slot
            trajectories[vid] = {
                "original_sat": cat.sats[fi],
                "burns": [{"after_sat": cand["mod"]["satrec"], "burn_time_jd": ctx["burn_jd"], "event_id": ev["id"]}],
                "burn_times_jd": [ctx["burn_jd"]],
                "catalog_index": fi,
                "epoch_jd": float(cat.epoch_jd[fi]),
            }
            meta[vid] = {"fleet_index": fi, "slot": slot, "event_id": ev["id"], "cand": cand, "ctx": ctx, "event": ev}
        print(f"  {cat.names[fi]}: {len(picked)} alternative candidates (from {len(ctx['candidates'])} safe)", flush=True)

    if not trajectories:
        print("Nothing to optimise.")
        return

    t0_time = time.time()
    last = 0.0

    def progress(p: dict) -> None:
        nonlocal last
        now = time.time()
        stage = p.get("stage")
        if now - last < 5.0 and stage not in ("rescreen_refine",):
            return
        last = now
        print(
            f"[{stage}] {p.get('progress', 0) * 100:5.1f}% steps={p.get('completed_steps', 0)}/{p.get('total_steps', 0)}"
            f" hits={p.get('hits', 0)} clusters={p.get('clusters', 0)} elapsed={p.get('elapsed_s', 0):.1f}s",
            flush=True,
        )

    screened = burn.screen_trajectories(
        cat,
        t0,
        trajectories,
        workers=args.workers,
        progress_cb=progress,
        dt_s=15.0,
        spatial_km=150.0,
    )
    print(f"Screened {len(trajectories)} virtual trajectories in {screened['elapsed_s']}s; events={len(screened['all_events'])}", flush=True)

    # Baseline events per fleet satellite.
    baseline_by_fleet: dict[int, list[dict]] = {}
    for base in events:
        if not base.get("fleet"):
            continue
        i, j = int(base["i"]), int(base["j"])
        fi = i if bool(cat.objects[i].get("fleet")) else j
        baseline_by_fleet.setdefault(fi, []).append(base)

    events_by_vid: dict[int, list[dict]] = {}
    for ev in screened["all_events"]:
        events_by_vid.setdefault(int(ev["fleet_index"]), []).append(ev)

    summary = {}
    selections = {}
    for fi in problematic:
        if not any(m["fleet_index"] == fi for m in meta.values()):
            continue
        scored = []
        for vid, m in meta.items():
            if m["fleet_index"] != fi:
                continue
            new_for_cand = []
            for ev in events_by_vid.get(vid, []):
                oi = int(ev["other_index"])
                matched = False
                for base in baseline_by_fleet.get(fi, []):
                    if {int(base["i"]), int(base["j"])} != {fi, oi}:
                        continue
                    if abs(float(base["tca_s"]) - float(ev["tca_s"])) <= 150.0:
                        matched = True
                        break
                if not matched and (ev["miss_km"] <= 1.0 or ev["pc"] >= PC_THRESHOLD):
                    new_for_cand.append(ev)
            new_high = [e for e in new_for_cand if e["pc"] >= PC_THRESHOLD]
            cand = m["cand"]
            score = (
                len(new_high),
                len(new_for_cand),
                abs(cand["dv"]),
                cand["pc"],
                -cand["miss_km"],
            )
            scored.append((score, vid, m, new_for_cand, new_high))
        scored.sort(key=lambda x: x[0])
        best = scored[0]
        zero = [s for s in scored if s[0][0] == 0 and s[0][1] == 0]
        print(
            f"  {cat.names[fi]}: best vid={best[1]} dv={best[2]['cand']['dv']*1000:.3f} m/s "
            f"new={len(best[3])} high={len(best[4])} | zero-new candidates: {len(zero)}",
            flush=True,
        )
        if best[3]:
            for e in best[3][:6]:
                print(
                    f"      new {cat.names[e['other_index']]} tca={e['tca_s']/3600:.2f}h "
                    f"miss={e['miss_km']*1000:.0f}m pc={e['pc']:.2e}",
                    flush=True,
                )
        summary[cat.names[fi]] = {
            "fleet_index": fi,
            "event_id": best[2]["event_id"],
            "best_vid": best[1],
            "best_dv_m_s": best[2]["cand"]["dv"] * 1000.0,
            "best_direction": "prograde" if best[2]["cand"]["dv"] >= 0 else "retrograde",
            "best_after_pc": best[2]["cand"]["pc"],
            "best_after_miss_km": best[2]["cand"]["miss_km"],
            "new_conjunctions": len(best[3]),
            "new_high_risk": len(best[4]),
            "zero_new_candidates": len(zero),
            "candidates_tested": sum(1 for m in meta.values() if m["fleet_index"] == fi),
        }
        selections[str(fi)] = {
            "fleet_index": fi,
            "event_id": best[2]["event_id"],
            "dv": best[2]["cand"]["dv"],
            "zero_new": len(best[3]) == 0,
            "new_conjunctions": best[3],
            "new_high_risk": best[4],
        }
    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_s": round(time.time() - t0_time, 3),
        "problematic": problematic,
        "summary": summary,
        "selections": selections,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w") as fh:
        json.dump(out, fh, indent=2)
    print(json.dumps(summary, indent=2), flush=True)
    print(f"Wrote {args.output}", flush=True)


if __name__ == "__main__":
    main()
