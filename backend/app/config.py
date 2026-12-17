"""Runtime configuration for the LYRA collision-avoidance control room."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
DATA_DIR = Path(os.environ.get("SAT_DATA_DIR", BACKEND_DIR / "data"))
CATALOG_TLE_PATH = DATA_DIR / "catalog.tle"
CATALOG_META_PATH = DATA_DIR / "catalog_meta.json"
SCREENING_CACHE_PATH = Path(os.environ.get("SAT_SCREENING_CACHE", ROOT / "data" / "screening_cache.json"))
BURN_CACHE_PATH = Path(os.environ.get("SAT_BURN_CACHE", ROOT / "data" / "burn_cache.json"))
FRONTEND_DIST = ROOT / "frontend" / "dist"

# Screening defaults.  The 5-second grid with a 50 km spatial query radius
# guarantees detection of every conjunction inside the 1 km catalogue volume
# for LEO relative velocities up to ~16 km/s, because
#   0.5 * 16 km/s * 5 s + 1 km = 41 km < 50 km.
SCREEN_DT_S = float(os.environ.get("SAT_SCREEN_DT", "5.0"))
SCREEN_SPATIAL_KM = float(os.environ.get("SAT_SCREEN_SPATIAL_KM", "50.0"))
SCREEN_EVENT_RADIUS_KM = float(os.environ.get("SAT_SCREEN_RADIUS_KM", "1.0"))
FLEET_EVENT_RADIUS_KM = float(os.environ.get("SAT_FLEET_RADIUS_KM", "25.0"))
FLEET_SPATIAL_KM = float(os.environ.get("SAT_FLEET_SPATIAL_KM", "65.0"))
SCREEN_DAYS = int(os.environ.get("SAT_SCREEN_DAYS", "7"))
PC_THRESHOLD = float(os.environ.get("SAT_PC_THRESHOLD", "1e-4"))
PC_NOTIFY_FLOOR = float(os.environ.get("SAT_PC_NOTIFY_FLOOR", "1e-7"))

# Burn planning defaults.
BURN_LEAD_TIME_S = float(os.environ.get("SAT_BURN_LEAD_S", "2400"))  # 40 min before TCA
BURN_TARGET_MISS_KM = float(os.environ.get("SAT_BURN_TARGET_MISS_KM", "2.0"))
BURN_MAX_DV_KM_S = float(os.environ.get("SAT_BURN_MAX_DV_KM_S", "0.005"))  # 5 m/s
BURN_MIN_DV_KM_S = float(os.environ.get("SAT_BURN_MIN_DV_KM_S", "0.00002"))  # 0.02 m/s

# Screening workers.  Override with SAT_WORKERS=1 for deterministic tests.
DEFAULT_WORKERS = int(os.environ.get("SAT_WORKERS", str(max(1, min(16, (os.cpu_count() or 4) - 2)))))
LIVE_TICK_HZ = float(os.environ.get("SAT_LIVE_TICK_HZ", "1.0"))
