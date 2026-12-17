#!/usr/bin/env python3
"""Plan avoidance burns for all high-risk fleet events and re-screen."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.burn import build_burn_cache, save_burn_cache  # noqa: E402
from app.catalog import Catalog  # noqa: E402
from app.config import BURN_CACHE_PATH, SCREENING_CACHE_PATH  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--no-verify", action="store_true")
    parser.add_argument("--lead-time", type=float, default=None)
    parser.add_argument("--output", type=str, default=str(BURN_CACHE_PATH))
    args = parser.parse_args()

    catalog = Catalog.load()
    t0 = float(catalog.summary["t0_jd"])
    with open(SCREENING_CACHE_PATH, "r") as fh:
        cache = json.load(fh)
    events = cache["events"]
    kwargs = {"workers": args.workers, "verify": not args.no_verify}
    if args.lead_time is not None:
        kwargs["lead_time_s"] = args.lead_time

    last = 0.0

    def progress(p: dict) -> None:
        nonlocal last
        now = time.time()
        stage = p.get("stage")
        if stage == "burn_plan":
            if p["done"] == p["total"] or p["done"] % 5 == 0:
                print(f"[burn_plan] {p['done']}/{p['total']}", flush=True)
            return
        if now - last < 4.0 and stage not in ("rescreen_start", "rescreen_refine"):
            return
        last = now
        extra = ""
        if stage == "rescreen_coarse":
            extra = f" hits={p.get('hits', 0)}"
        elif stage == "rescreen_refine":
            extra = f" clusters={p.get('clusters', 0)} refined={p.get('refined', 0)}"
        print(
            f"[{stage}] {p.get('progress', 0) * 100:5.1f}% steps={p.get('completed_steps', 0)}/{p.get('total_steps', 0)}"
            f" elapsed={p.get('elapsed_s', 0):.1f}s{extra}",
            flush=True,
        )

    print(f"Planning burns for {sum(1 for e in events if e.get('requires_maneuver'))} fleet events...", flush=True)
    payload = build_burn_cache(catalog, t0, events, progress_cb=progress, **kwargs)
    payload["t0_iso"] = catalog.summary.get("t0")
    save_burn_cache(payload, args.output)
    ver = payload.get("verification") or {}
    print(
        json.dumps(
            {
                "output": args.output,
                "plans": len(payload["plans"]),
                "burn_records": len(payload["burn_records"]),
                "verified": ver.get("plans_verified"),
                "no_new_conjunctions": ver.get("no_new_conjunctions"),
                "no_new_high_risk": ver.get("no_new_high_risk_conjunctions"),
                "new_conjunctions": len(ver.get("new_conjunctions", [])),
                "new_high_risk": len(ver.get("new_high_risk_conjunctions", [])),
                "rescreen_elapsed_s": ver.get("elapsed_s"),
            },
            indent=2,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
