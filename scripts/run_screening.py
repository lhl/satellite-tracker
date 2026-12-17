#!/usr/bin/env python3
"""Run the 7-day all-on-all SGP4 screening and write the cache."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.catalog import Catalog  # noqa: E402
from app.config import SCREENING_CACHE_PATH  # noqa: E402
from app.screening import ScreeningParams, save_cache, screen_catalog  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--days", type=int, default=None)
    parser.add_argument("--dt", type=float, default=None)
    parser.add_argument("--output", type=str, default=str(SCREENING_CACHE_PATH))
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    catalog = Catalog.load()
    t0 = float(catalog.summary["t0_jd"])
    kwargs = {}
    if args.dt is not None:
        kwargs["dt_s"] = args.dt
    params = ScreeningParams(**kwargs)

    last_print = 0.0

    def progress(p: dict) -> None:
        nonlocal last_print
        now = time.time()
        if args.quiet and p.get("stage") not in ("coarse_start", "done"):
            if now - last_print < 5.0:
                return
        last_print = now
        extra = ""
        if p.get("stage") == "coarse":
            extra = f" hits={p.get('hits', 0)}"
        elif p.get("stage") == "refine":
            extra = f" clusters={p.get('clusters', 0)} refined={p.get('refined', 0)}"
        elif p.get("stage") == "done":
            extra = f" events={p.get('events', 0)} elapsed={p.get('elapsed_s', 0):.1f}s"
        print(
            f"[{p.get('stage')}] {p.get('progress', 0) * 100:5.1f}% "
            f"steps={p.get('completed_steps', 0)}/{p.get('total_steps', 0)}"
            f" elapsed={p.get('elapsed_s', 0):.1f}s{extra}",
            flush=True,
        )

    print(f"Catalog: {len(catalog)} objects ({len(catalog.fleet_indices)} fleet); window={params.days} days, dt={params.dt_s}s", flush=True)
    payload = screen_catalog(catalog, t0, params=params, workers=args.workers, progress_cb=progress, days=args.days)
    payload["t0_iso"] = catalog.summary.get("t0")
    save_cache(payload, args.output)
    print(json.dumps({"output": args.output, "stats": payload["stats"], "elapsed_s": payload["elapsed_s"]}, indent=2))


if __name__ == "__main__":
    main()
