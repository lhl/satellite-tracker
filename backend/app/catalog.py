"""Catalogue loading, SGP4 propagation and coordinate transforms."""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

import numpy as np
from sgp4.api import Satrec, SatrecArray, WGS72

from .config import CATALOG_META_PATH, CATALOG_TLE_PATH
from .tle import gmst_rad, load_tle_file, tle_epoch_jd

WGS84_A = 6378.137
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)


def eci_to_ecef(r_eci_km: np.ndarray, jd_full: float) -> np.ndarray:
    """Rotate ECI position vector(s) into Earth-fixed coordinates (km)."""
    theta = gmst_rad(jd_full)
    c, s = math.cos(theta), math.sin(theta)
    r = np.asarray(r_eci_km, dtype=float)
    x = c * r[..., 0] + s * r[..., 1]
    y = -s * r[..., 0] + c * r[..., 1]
    z = r[..., 2]
    return np.stack([x, y, z], axis=-1)


def ecef_to_geodetic(r_ecef_km: np.ndarray) -> tuple[float, float, float]:
    """Convert an ECEF position (km) to WGS-84 latitude, longitude, altitude."""
    x, y, z = (float(r_ecef_km[0]), float(r_ecef_km[1]), float(r_ecef_km[2]))
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    if p < 1e-9:
        lat = math.copysign(math.pi / 2, z)
        alt = abs(z) - WGS84_A * (1 - WGS84_F)
        return math.degrees(lat), math.degrees(lon), alt
    lat = math.atan2(z, p * (1 - WGS84_E2))
    for _ in range(6):
        sin_lat = math.sin(lat)
        n = WGS84_A / math.sqrt(1 - WGS84_E2 * sin_lat * sin_lat)
        alt = p / math.cos(lat) - n
        lat = math.atan2(z, p * (1 - WGS84_E2 * n / (n + alt)))
    sin_lat = math.sin(lat)
    n = WGS84_A / math.sqrt(1 - WGS84_E2 * sin_lat * sin_lat)
    alt = p / math.cos(lat) - n
    return math.degrees(lat), math.degrees(lon), alt


@dataclass
class Catalog:
    """In-memory catalogue with fast vectorised SGP4 propagation."""

    names: list[str]
    line1s: list[str]
    line2s: list[str]
    objects: list[dict]
    sats: list[Satrec]
    sat_array: SatrecArray
    norad_to_index: dict[int, int]
    fleet_indices: np.ndarray
    epoch_jd: np.ndarray
    summary: dict

    @classmethod
    def load(cls) -> "Catalog":
        records = load_tle_file(str(CATALOG_TLE_PATH))
        with open(CATALOG_META_PATH, "r") as fh:
            meta_payload = json.load(fh)
        objects = meta_payload["objects"]
        if len(records) != len(objects):
            raise ValueError(f"catalogue TLE/meta length mismatch: {len(records)} != {len(objects)}")
        names = [r.name for r in records]
        line1s = [r.line1 for r in records]
        line2s = [r.line2 for r in records]
        sats = [Satrec.twoline2rv(r.line1, r.line2, WGS72) for r in records]
        bad = [i for i, s in enumerate(sats) if s.error != 0]
        if bad:
            raise ValueError(f"{len(bad)} catalogue records failed SGP4 initialisation (first: {bad[:5]})")
        sat_array = SatrecArray(sats)
        norad_to_index = {int(o["norad_id"]): i for i, o in enumerate(objects)}
        fleet_indices = np.array([i for i, o in enumerate(objects) if o.get("fleet")], dtype=int)
        epoch_jd = np.zeros(len(records), dtype=float)
        for i, rec in enumerate(records):
            epoch_jd[i] = tle_epoch_jd(rec.line1)
        summary = dict(meta_payload.get("summary", {}))
        summary.update(
            {
                "total_count": len(records),
                "fleet_count": int(len(fleet_indices)),
                "by_type": dict(Counter(o.get("type", "UNK") for o in objects)),
                "by_orbit_class": dict(Counter(o.get("orbit_class", "UNKNOWN") for o in objects)),
                "by_source": dict(
                    Counter(
                        "lyra-fleet"
                        if o.get("fleet")
                        else ("celestrak" if str(o.get("source", "")).startswith("celestrak") else "satcat-derived")
                        for o in objects
                    )
                ),
            }
        )
        return cls(
            names=names,
            line1s=line1s,
            line2s=line2s,
            objects=objects,
            sats=sats,
            sat_array=sat_array,
            norad_to_index=norad_to_index,
            fleet_indices=fleet_indices,
            epoch_jd=epoch_jd,
            summary=summary,
        )

    def __len__(self) -> int:
        return len(self.objects)

    def propagate_eci(self, jd_full: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Propagate the whole catalogue at one epoch.

        Returns (errors, positions_km (N,3), velocities_km_s (N,3)).
        """
        jd = math.floor(jd_full)
        fr = jd_full - jd
        e, r, v = self.sat_array.sgp4(np.array([jd], dtype=float), np.array([fr], dtype=float))
        return e[:, 0], r[:, 0, :], v[:, 0, :]

    def propagate_eci_times(self, times_jd_full: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Propagate the whole catalogue at multiple epochs.

        Returns (errors (N,T), positions (N,T,3), velocities (N,T,3)).
        """
        times = np.asarray(times_jd_full, dtype=float)
        jd = np.floor(times)
        fr = times - jd
        return self.sat_array.sgp4(jd, fr)

    def state(self, index: int, jd_full: float) -> tuple[np.ndarray, np.ndarray]:
        """Propagate one object, returning (r_km, v_km_s)."""
        jd = math.floor(jd_full)
        fr = jd_full - jd
        e, r, v = self.sats[index].sgp4(jd, fr)
        if e:
            raise ValueError(f"SGP4 error {e} for {self.names[index]} at JD {jd_full}")
        return np.asarray(r, dtype=float), np.asarray(v, dtype=float)

    def state_with_error(self, index: int, jd_full: float) -> tuple[int, np.ndarray, np.ndarray]:
        jd = math.floor(jd_full)
        fr = jd_full - jd
        e, r, v = self.sats[index].sgp4(jd, fr)
        return int(e), np.asarray(r, dtype=float), np.asarray(v, dtype=float)

    def positions_ecef(self, jd_full: float) -> tuple[np.ndarray, int]:
        """Return float32 ECEF positions (N,3) in km plus invalid count."""
        e, r, _ = self.propagate_eci(jd_full)
        valid = e == 0
        r_clean = np.where(valid[:, None], r, 0.0)
        ecef = eci_to_ecef(r_clean, jd_full)
        return ecef.astype(np.float32), int(np.count_nonzero(~valid))

    def object_public(self, index: int) -> dict:
        o = self.objects[index]
        return {
            "index": index,
            "norad_id": int(o["norad_id"]),
            "name": o["name"],
            "type": o.get("type", "UNK"),
            "owner": o.get("owner", ""),
            "rcs": o.get("rcs"),
            "orbit_class": o.get("orbit_class", "UNKNOWN"),
            "fleet": bool(o.get("fleet")),
            "source": "lyra-fleet" if o.get("fleet") else ("celestrak" if str(o.get("source", "")).startswith("celestrak") else "satcat-derived"),
        }

    def fleet_public(self) -> list[dict]:
        out = []
        for idx in self.fleet_indices:
            o = self.objects[int(idx)]
            out.append(
                {
                    "index": int(idx),
                    "norad_id": int(o["norad_id"]),
                    "name": o["name"],
                    "type": o.get("type", "PAY"),
                    "owner": "LYRA",
                    "orbit_class": o.get("orbit_class", "LEO"),
                    "fleet": True,
                }
            )
        return out

    def compact_catalog(self) -> dict:
        """Metadata needed by the browser for client-side labels/search."""
        return {
            "names": [o["name"] for o in self.objects],
            "norad_ids": [int(o["norad_id"]) for o in self.objects],
            "types": [o.get("type", "UNK") for o in self.objects],
            "fleet_indices": [int(i) for i in self.fleet_indices],
        }
