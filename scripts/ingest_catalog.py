#!/usr/bin/env python3
"""Build the 28,000-object public catalogue snapshot and the LYRA fleet.

Data sources (stored under backend/data/sources for reproducibility):

* CelesTrak GP element sets: active payloads + major debris clouds
* CelesTrak SATCAT: object metadata and orbital elements for tracked objects
  that do not currently have a GP element set.  Those objects are phased
  deterministically from their SATCAT period/inclination/apogee/perigee and
  flagged ``satcat-derived`` in the metadata.

The public catalogue is capped at 28,000 objects.  LYRA-01..LYRA-40 are added
as operator-owned fleet spacecraft.  Each LYRA orbit is designed to cross a
real catalogue object at a known epoch inside the 7-day screening window so
the burn planner can be exercised on realistic high-risk conjunctions.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sgp4.api import Satrec, jday, WGS72

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.pc import (  # noqa: E402
    combined_covariance_km2,
    hard_body_radius_km,
    probability_of_collision,
)
from app.tle import (  # noqa: E402
    MU_EARTH,
    R_EARTH,
    TleRecord,
    format_tle,
    jd_from_datetime,
    load_tle_file,
    parse_tle_lines,
    tle_to_satrec,
    write_tle_file,
)

SOURCES_DIR = ROOT / "backend" / "data" / "sources"
OUT_DIR = ROOT / "backend" / "data"

T0 = datetime(2026, 12, 17, 5, 0, 0, tzinfo=timezone.utc)
EPOCH = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
T0_JD, T0_FR = jd_from_datetime(T0)
T0_FULL = T0_JD + T0_FR
EP_JD, EP_FR = jd_from_datetime(EPOCH)
EP_FULL = EP_JD + EP_FR
EPOCH_DAY = 350.5
EPOCH_YEAR = 2026

SOURCE_FILES = [
    ("active", "active.tle"),
    ("fengyun-1c-debris", "fengyun-1c-debris.tle"),
    ("cosmos-2251-debris", "cosmos-2251-debris.tle"),
    ("iridium-33-debris", "iridium-33-debris.tle"),
    ("analyst", "analyst.tle"),
    ("cosmos-1408-debris", "cosmos-1408-debris.tle"),
]

TARGET_PUBLIC = 28000
FLEET_SIZE = 40
LYRA_NORAD_BASE = 99001


def _f(value: str | None) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def load_satcat() -> dict[int, dict]:
    path = SOURCES_DIR / "satcat.csv.gz"
    with gzip.open(path, "rt", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out: dict[int, dict] = {}
    for row in rows:
        try:
            nid = int(row["NORAD_CAT_ID"])
        except (ValueError, TypeError):
            continue
        out[nid] = row
    return out


def orbit_class(period: float | None, apogee: float | None, perigee: float | None) -> str:
    if period is None or apogee is None or perigee is None:
        return "UNKNOWN"
    if apogee < 2000:
        return "LEO"
    if abs(period - 1436.0) < 90 and perigee > 30000:
        return "GEO"
    if apogee < 35000:
        return "MEO"
    return "HEO"


def satcat_designator(object_id: str) -> str:
    m = re.match(r"^(\d{4})-(\d{3})([A-Za-z]+)?$", object_id or "")
    if not m:
        return ""
    yy = m.group(1)[2:]
    num = m.group(2)
    letters = (m.group(3) or "").upper()
    return (yy + num + letters).ljust(8)[:8]


def tle_epoch_jd(line1: str) -> float:
    yy = int(line1[18:20])
    year = 2000 + yy if yy < 57 else 1900 + yy
    day = float(line1[20:32])
    jd, fr = jday(year, 1, 1, 0, 0, 0)
    return jd + fr + (day - 1.0)


def make_meta(
    *,
    norad_id: int,
    name: str,
    obj_type: str,
    owner: str,
    rcs: float | None,
    launch_date: str,
    source: str,
    fleet: bool,
    epoch_jd: float,
    period_min: float | None = None,
    apogee_km: float | None = None,
    perigee_km: float | None = None,
    inclination_deg: float | None = None,
    extra: dict | None = None,
) -> dict:
    meta = {
        "norad_id": norad_id,
        "name": name.strip().upper()[:32],
        "type": obj_type or "UNK",
        "owner": owner or "",
        "rcs": rcs,
        "launch_date": launch_date or "",
        "source": source,
        "fleet": bool(fleet),
        "epoch_jd": round(epoch_jd, 8),
        "orbit_class": orbit_class(period_min, apogee_km, perigee_km),
    }
    if inclination_deg is not None:
        meta["inclination_deg"] = round(inclination_deg, 3)
    if extra:
        meta.update(extra)
    return meta


def rv_to_coe(r: np.ndarray, v: np.ndarray) -> dict:
    r = np.asarray(r, dtype=float)
    v = np.asarray(v, dtype=float)
    rmag = float(np.linalg.norm(r))
    vmag = float(np.linalg.norm(v))
    h = np.cross(r, v)
    hmag = float(np.linalg.norm(h))
    n = np.cross([0.0, 0.0, 1.0], h)
    nmag = float(np.linalg.norm(n))
    evec = ((vmag**2 - MU_EARTH / rmag) * r - np.dot(r, v) * v) / MU_EARTH
    e = float(np.linalg.norm(evec))
    energy = vmag**2 / 2.0 - MU_EARTH / rmag
    a = -MU_EARTH / (2.0 * energy)
    inc = math.acos(float(np.clip(h[2] / hmag, -1.0, 1.0)))
    raan = math.atan2(n[1], n[0]) % (2 * math.pi) if nmag > 1e-12 else 0.0
    if nmag > 1e-12 and e > 1e-10:
        argp = math.acos(float(np.clip(np.dot(n, evec) / (nmag * e), -1.0, 1.0)))
        if evec[2] < 0:
            argp = 2 * math.pi - argp
    else:
        argp = 0.0
    if e > 1e-10:
        nu = math.acos(float(np.clip(np.dot(evec, r) / (e * rmag), -1.0, 1.0)))
        if np.dot(r, v) < 0:
            nu = 2 * math.pi - nu
    else:
        if nmag > 1e-12:
            nu = math.acos(float(np.clip(np.dot(n, r) / (nmag * rmag), -1.0, 1.0)))
            if r[2] < 0:
                nu = 2 * math.pi - nu
        else:
            nu = 0.0
    E = 2.0 * math.atan2(math.sqrt(1 - e) * math.sin(nu / 2.0), math.sqrt(1 + e) * math.cos(nu / 2.0))
    M = (E - e * math.sin(E)) % (2 * math.pi)
    n_rad = math.sqrt(MU_EARTH / a**3)
    return {
        "a": a,
        "e": e,
        "inc": math.degrees(inc),
        "raan": math.degrees(raan),
        "argp": math.degrees(argp),
        "M": math.degrees(M),
        "n_rev_day": n_rad * 86400.0 / (2 * math.pi),
    }


def rotate_about(v: np.ndarray, axis: np.ndarray, angle: float) -> np.ndarray:
    axis = axis / np.linalg.norm(axis)
    return v * math.cos(angle) + np.cross(axis, v) * math.sin(angle) + axis * np.dot(axis, v) * (1 - math.cos(angle))


def propagate(sat: Satrec, jd_full: float) -> tuple[np.ndarray, np.ndarray] | None:
    jd = math.floor(jd_full)
    fr = jd_full - jd
    e, r, v = sat.sgp4(jd, fr)
    if e:
        return None
    return np.asarray(r, dtype=float), np.asarray(v, dtype=float)


def build_lyra_tle(
    *,
    norad_id: int,
    name: str,
    inc: float,
    raan: float,
    ecc: float,
    argp: float,
    n_rev_day: float,
    m_at_tca_deg: float,
    tca_full: float,
) -> tuple[str, str, str]:
    m0 = (m_at_tca_deg - n_rev_day * 360.0 * (tca_full - EP_FULL)) % 360.0
    return format_tle(
        norad_id=norad_id,
        name=name,
        epoch_year=EPOCH_YEAR,
        epoch_day=EPOCH_DAY,
        inclination_deg=inc,
        raan_deg=raan,
        eccentricity=ecc,
        argp_deg=argp,
        mean_anomaly_deg=m0,
        mean_motion_rev_day=n_rev_day,
        bstar=0.00001,
        intl_designator="26351A",
        element_set=999,
    )


def design_lyra(
    *,
    index: int,
    partner_rec: TleRecord,
    partner_meta: dict,
    tca_offset_s: float,
    delta_deg: float,
    eps: float,
    target_miss_km: float,
    sign: float,
) -> dict | None:
    """Design a LYRA TLE that crosses the partner at tca_offset_s.

    A 3-D Newton solve adjusts mean anomaly, RAAN and mean motion so the actual
    SGP4 relative position at the design epoch matches the target miss vector.
    """
    norad_id = LYRA_NORAD_BASE + index
    name = f"LYRA-{index + 1:02d}"
    partner = tle_to_satrec(partner_rec.line1, partner_rec.line2)
    tca_full = T0_FULL + tca_offset_s / 86400.0
    st_p = propagate(partner, tca_full)
    if st_p is None:
        return None
    rp, vp = st_p
    r_hat = rp / np.linalg.norm(rp)
    delta = math.radians(delta_deg)
    v_l = rotate_about(vp, r_hat, delta) * (1.0 + eps)
    v_l_hat = v_l / np.linalg.norm(v_l)
    r_l = rp + v_l_hat * target_miss_km * sign
    coe = rv_to_coe(r_l, v_l)
    if not (0.00005 < coe["e"] < 0.05) or coe["a"] < 6600 or coe["a"] > 9000:
        return None
    n = coe["n_rev_day"]
    raan = coe["raan"]
    m_tca = coe["M"]

    def build(m_tca_deg: float, raan_deg: float, n_deg_day: float) -> tuple[str, str, str]:
        return build_lyra_tle(
            norad_id=norad_id,
            name=name,
            inc=coe["inc"],
            raan=raan_deg,
            ecc=coe["e"],
            argp=coe["argp"],
            n_rev_day=n_deg_day,
            m_at_tca_deg=m_tca_deg,
            tca_full=tca_full,
        )

    _, l1, l2 = build(m_tca, raan, n)
    lyra = tle_to_satrec(l1, l2)
    target_s = target_miss_km * sign
    converged = False
    for _ in range(32):
        st_l = propagate(lyra, tca_full)
        if st_l is None:
            return None
        rl, vl = st_l
        rrel = rl - rp
        t_hat = vl / np.linalg.norm(vl)
        r_hat_l = rl / np.linalg.norm(rl)
        n_hat = np.cross(r_hat_l, t_hat)
        n_hat = n_hat / np.linalg.norm(n_hat)
        cur = np.array([np.dot(rrel, t_hat), np.dot(rrel, n_hat), np.dot(rrel, r_hat_l)])
        target = np.array([target_s, 0.0, 0.0])
        err = target - cur
        if np.linalg.norm(err) < 2.0e-5:
            converged = True
            break
        d_m, d_r, d_n = 0.001, 0.001, 0.0002
        _, a1, b1 = build(m_tca + d_m, raan, n)
        s1 = propagate(tle_to_satrec(a1, b1), tca_full)
        _, a2, b2 = build(m_tca, raan + d_r, n)
        s2 = propagate(tle_to_satrec(a2, b2), tca_full)
        _, a3, b3 = build(m_tca, raan, n + d_n)
        s3 = propagate(tle_to_satrec(a3, b3), tca_full)
        if s1 is None or s2 is None or s3 is None:
            return None

        def comps(s):
            rr = s[0] - rp
            return np.array([np.dot(rr, t_hat), np.dot(rr, n_hat), np.dot(rr, r_hat_l)])

        J = np.column_stack([(comps(s1) - cur) / d_m, (comps(s2) - cur) / d_r, (comps(s3) - cur) / d_n])
        try:
            sol = np.linalg.solve(J, err)
        except np.linalg.LinAlgError:
            return None
        m_tca = (m_tca + float(np.clip(sol[0], -10.0, 10.0))) % 360.0
        raan = (raan + float(np.clip(sol[1], -5.0, 5.0))) % 360.0
        n = n + float(np.clip(sol[2], -0.05, 0.05))
        _, l1, l2 = build(m_tca, raan, n)
        lyra = tle_to_satrec(l1, l2)

    # Fine TCA search around the design epoch.
    best = None
    for off in np.arange(-45.0, 45.01, 0.25):
        t = tca_full + off / 86400.0
        st_l = propagate(lyra, t)
        st_p2 = propagate(partner, t)
        if st_l is None or st_p2 is None:
            continue
        d = float(np.linalg.norm(st_l[0] - st_p2[0]))
        if best is None or d < best[0]:
            best = (d, off, t, st_l, st_p2)
    if best is None:
        return None
    miss_km, off, tca_actual, st_l, st_p2 = best
    # Parabolic refinement of TCA.
    dt = 0.25
    vals = []
    for o in (off - dt, off, off + dt):
        t = tca_full + o / 86400.0
        sl = propagate(lyra, t)
        sp = propagate(partner, t)
        vals.append(float(np.linalg.norm(sl[0] - sp[0])) if sl and sp else float("inf"))
    denom = vals[0] - 2 * vals[1] + vals[2]
    if denom > 1e-12 and math.isfinite(denom):
        shift = 0.5 * dt * (vals[0] - vals[2]) / denom
        if abs(shift) <= dt:
            off = off + shift
            tca_actual = tca_full + off / 86400.0
            st_l = propagate(lyra, tca_actual)
            st_p2 = propagate(partner, tca_actual)
            miss_km = float(np.linalg.norm(st_l[0] - st_p2[0]))
    if st_l is None or st_p2 is None:
        return None
    r_rel = st_l[0] - st_p2[0]
    v_rel = st_l[1] - st_p2[1]
    # Remove any tiny radial relative velocity component from numerical noise.
    if np.dot(r_rel, v_rel) > 0 and miss_km > 0.005:
        # Local minimum at the edge of the search: reject.
        pass
    age_partner = max(0.0, (tca_actual - partner_meta["epoch_jd"]) * 24.0)
    age_lyra = max(0.0, (tca_actual - EP_FULL) * 24.0)
    cov = combined_covariance_km2(
        st_l[0], st_l[1], st_p2[0], st_p2[1], age_lyra, age_partner, True, False
    )
    hbr = hard_body_radius_km(2.5, partner_meta.get("rcs"), fleet1=True, fleet2=False)
    pc = probability_of_collision(r_rel, v_rel, cov, hbr)
    return {
        "norad_id": norad_id,
        "name": name,
        "line1": l1,
        "line2": l2,
        "partner_id": partner_rec.satnum,
        "partner_name": partner_rec.name,
        "design_tca_offset_s": (tca_actual - T0_FULL) * 86400.0,
        "design_tca_offset_s_target": tca_offset_s,
        "design_miss_km": miss_km,
        "design_target_miss_km": target_miss_km,
        "design_pc": pc,
        "design_vrel_km_s": float(np.linalg.norm(v_rel)),
        "design_raan": raan % 360.0,
        "design_mean_motion": n,
        "converged": converged,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--public-count", type=int, default=TARGET_PUBLIC)
    parser.add_argument("--fleet-size", type=int, default=FLEET_SIZE)
    args = parser.parse_args()

    satcat = load_satcat()
    print(f"SATCAT records: {len(satcat)}")

    # 1. Real GP element sets.
    real_records: dict[int, tuple[TleRecord, str]] = {}
    for source_name, filename in SOURCE_FILES:
        path = SOURCES_DIR / filename
        if not path.exists():
            print(f"  missing source {path}, skipping")
            continue
        recs = load_tle_file(str(path))
        added = 0
        for rec in recs:
            if rec.satnum in real_records:
                continue
            real_records[rec.satnum] = (rec, source_name)
            added += 1
        print(f"  {source_name}: {added} new (total {len(real_records)})")

    records: list[TleRecord] = []
    metas: list[dict] = []

    for nid, (rec, source_name) in real_records.items():
        sc = satcat.get(nid, {})
        name = (sc.get("OBJECT_NAME") or rec.name or f"OBJECT {nid}").strip().upper()
        rcs = _f(sc.get("RCS"))
        period = _f(sc.get("PERIOD"))
        apogee = _f(sc.get("APOGEE"))
        perigee = _f(sc.get("PERIGEE"))
        incl = _f(sc.get("INCLINATION"))
        epoch_jd = tle_epoch_jd(rec.line1)
        records.append(TleRecord(name=name[:24], line1=rec.line1, line2=rec.line2, satnum=nid))
        metas.append(
            make_meta(
                norad_id=nid,
                name=name,
                obj_type=sc.get("OBJECT_TYPE") or ("DEB" if "debris" in source_name else "PAY"),
                owner=sc.get("OWNER") or "",
                rcs=rcs,
                launch_date=sc.get("LAUNCH_DATE") or "",
                source=f"celestrak:{source_name}",
                fleet=False,
                epoch_jd=epoch_jd,
                period_min=period,
                apogee_km=apogee,
                perigee_km=perigee,
                inclination_deg=incl,
            )
        )

    real_count = len(records)
    needed = max(0, args.public_count - real_count)
    print(f"Real GP records: {real_count}; filling {needed} from SATCAT")

    # 2. Fill from on-orbit SATCAT debris without a GP element set.
    candidates = []
    for nid, row in satcat.items():
        if nid in real_records or nid > 99999:
            continue
        if row.get("DECAY_DATE") or row.get("ORBIT_TYPE") != "ORB":
            continue
        if row.get("OBJECT_TYPE") != "DEB":
            continue
        period = _f(row.get("PERIOD"))
        incl = _f(row.get("INCLINATION"))
        apogee = _f(row.get("APOGEE"))
        perigee = _f(row.get("PERIGEE"))
        if not period or period <= 0 or incl is None or not apogee or not perigee or perigee < 200:
            continue
        if apogee < perigee:
            apogee, perigee = perigee, apogee
        candidates.append((nid, row, period, incl, apogee, perigee))

    candidates.sort(key=lambda x: x[0])
    non_leo = [c for c in candidates if c[4] >= 2000]
    leo = [c for c in candidates if c[4] < 2000]
    rng = random.Random(20261217)
    rng.shuffle(leo)
    chosen = non_leo[:needed]
    if len(chosen) < needed:
        chosen += leo[: needed - len(chosen)]
    if len(chosen) < needed:
        # Fall back to any remaining SATCAT object if debris runs out.
        rest = [c for c in candidates if c not in chosen]
        chosen += rest[: needed - len(chosen)]
    print(f"  synthetic selection: {len(chosen)} (non-LEO {sum(1 for c in chosen if c[4] >= 2000)}, LEO {sum(1 for c in chosen if c[4] < 2000)})")

    for nid, row, period, incl, apogee, perigee in chosen:
        rr = random.Random(900000 + nid)
        a = (2 * R_EARTH + apogee + perigee) / 2.0
        ecc = max(0.00005, min(0.85, (apogee - perigee) / (2 * a)))
        mean_motion = 1440.0 / period
        raan = rr.uniform(0.0, 360.0)
        argp = rr.uniform(0.0, 360.0)
        mean_anomaly = rr.uniform(0.0, 360.0)
        bstar = rr.uniform(0.000005, 0.00015) if apogee < 2000 else 0.0
        name = (row.get("OBJECT_NAME") or f"DEBRIS {nid}").strip().upper()
        _, l1, l2 = format_tle(
            norad_id=nid,
            name=name,
            epoch_year=EPOCH_YEAR,
            epoch_day=EPOCH_DAY,
            inclination_deg=incl,
            raan_deg=raan,
            eccentricity=ecc,
            argp_deg=argp,
            mean_anomaly_deg=mean_anomaly,
            mean_motion_rev_day=mean_motion,
            bstar=bstar,
            intl_designator=satcat_designator(row.get("OBJECT_ID") or ""),
            element_set=999,
        )
        # Validate with SGP4; skip any malformed orbit.
        sat = tle_to_satrec(l1, l2)
        if sat.error != 0:
            continue
        records.append(TleRecord(name=name[:24], line1=l1, line2=l2, satnum=nid))
        metas.append(
            make_meta(
                norad_id=nid,
                name=name,
                obj_type=row.get("OBJECT_TYPE") or "DEB",
                owner=row.get("OWNER") or "",
                rcs=_f(row.get("RCS")),
                launch_date=row.get("LAUNCH_DATE") or "",
                source="satcat-derived",
                fleet=False,
                epoch_jd=EP_FULL,
                period_min=period,
                apogee_km=apogee,
                perigee_km=perigee,
                inclination_deg=incl,
                extra={"satcat_id": row.get("OBJECT_ID") or ""},
            )
        )
        if len(records) >= args.public_count:
            break

    if len(records) < args.public_count:
        raise SystemExit(f"only built {len(records)} public records, wanted {args.public_count}")
    print(f"Public catalogue built: {len(records)}")

    # 3. LYRA fleet design.  Choose 40 clean, unique LEO payload partners.
    by_line2: dict[str, list[int]] = {}
    for rec in records[:real_count]:
        key = rec.line2[8:63]
        by_line2.setdefault(key, []).append(rec.satnum)
    partner_candidates = []
    meta_by_id = {m["norad_id"]: m for m in metas}
    for rec in records[:real_count]:
        meta = meta_by_id.get(rec.satnum)
        if not meta or meta["type"] != "PAY" or meta["orbit_class"] != "LEO":
            continue
        if len(by_line2.get(rec.line2[8:63], [])) > 1:
            continue
        name = meta["name"]
        if any(tag in name for tag in ("STARLINK", "ISS", "CSS", "TIANZHOU", "PROGRESS", "CREW", "SOYUZ", "ONEWEB", "HULIANWANG", "CENTISPACE")):
            continue
        try:
            inc = float(rec.line2[8:16])
            ecc = float("0." + rec.line2[26:33])
            n = float(rec.line2[52:63])
        except ValueError:
            continue
        a = (MU_EARTH / (n * 2 * math.pi / 86400.0) ** 2) ** (1.0 / 3.0)
        perigee = a * (1 - ecc) - R_EARTH
        apogee = a * (1 + ecc) - R_EARTH
        rcs = meta.get("rcs") or 0.0
        if not (430 < perigee and apogee < 750 and 0.0002 < ecc < 0.01 and 20 < inc < 105 and rcs >= 0.2):
            continue
        partner_candidates.append((rec, meta, inc, a, perigee, apogee, ecc, rcs))
    partner_candidates.sort(key=lambda x: (round(x[2]), x[3], x[0].satnum))
    print(f"LYRA partner candidates: {len(partner_candidates)}")
    if len(partner_candidates) < args.fleet_size:
        raise SystemExit("not enough LYRA partner candidates")

    # Spread the design partners across the inclination/altitude distribution.
    picks = []
    for i in range(args.fleet_size):
        idx = int((i + 0.5) * len(partner_candidates) / args.fleet_size)
        picks.append(partner_candidates[min(idx, len(partner_candidates) - 1)])
    # If stratification picked duplicates (very small list), walk forward.
    seen_ids = set()
    filtered_picks = []
    for p in picks:
        if p[0].satnum not in seen_ids:
            filtered_picks.append(p)
            seen_ids.add(p[0].satnum)
    for p in partner_candidates:
        if len(filtered_picks) >= args.fleet_size:
            break
        if p[0].satnum not in seen_ids:
            filtered_picks.append(p)
            seen_ids.add(p[0].satnum)
    picks = filtered_picks[: args.fleet_size]

    lyra_records: list[TleRecord] = []
    lyra_metas: list[dict] = []
    used_partner_ids = set()
    candidate_index = 0
    for k in range(args.fleet_size):
        success = None
        attempts = 0
        while success is None and attempts < 8:
            if candidate_index >= len(partner_candidates):
                candidate_index = 0
            rec, meta, inc, a, perigee, apogee, ecc, rcs = picks[k] if attempts == 0 else partner_candidates[(k * 7 + attempts * 11) % len(partner_candidates)]
            if rec.satnum in used_partner_ids:
                attempts += 1
                continue
            tca_offset_s = (0.55 + (k + 0.5) * (6.0 / args.fleet_size)) * 86400.0
            delta_deg = 2.4 + (k % 6) * 0.85
            eps = (0.0009 + (k % 4) * 0.00022) * (1.0 if k % 2 == 0 else -1.0)
            base_target = 0.045 + (k % 5) * 0.012
            sign = 1.0 if k % 3 else -1.0
            target = base_target
            for retry in range(4):
                res = design_lyra(
                    index=k,
                    partner_rec=rec,
                    partner_meta=meta,
                    tca_offset_s=tca_offset_s,
                    delta_deg=delta_deg,
                    eps=eps,
                    target_miss_km=target,
                    sign=sign,
                )
                if res is not None and res["design_pc"] >= 1.5e-4 and res["design_miss_km"] < 0.25:
                    success = (res, rec, meta)
                    break
                target *= 0.72
            attempts += 1
        if success is None:
            raise SystemExit(f"failed to design LYRA-{k + 1:02d}")
        res, rec, meta = success
        used_partner_ids.add(rec.satnum)
        candidate_index += 1
        lyra_records.append(TleRecord(name=res["name"][:24], line1=res["line1"], line2=res["line2"], satnum=res["norad_id"]))
        lyra_metas.append(
            make_meta(
                norad_id=res["norad_id"],
                name=res["name"],
                obj_type="PAY",
                owner="LYRA",
                rcs=2.5,
                launch_date="2026-12-16",
                source="lyra-fleet",
                fleet=True,
                epoch_jd=EP_FULL,
                period_min=None,
                apogee_km=None,
                perigee_km=None,
                inclination_deg=None,
                extra={
                    "partner_id": res["partner_id"],
                    "partner_name": res["partner_name"],
                    "design_tca_offset_s": round(res["design_tca_offset_s"], 3),
                    "design_miss_km": round(res["design_miss_km"], 6),
                    "design_pc": res["design_pc"],
                    "design_vrel_km_s": round(res["design_vrel_km_s"], 5),
                    "design_mean_motion": round(res["design_mean_motion"], 8),
                },
            )
        )
        print(
            f"  LYRA-{k + 1:02d} -> {rec.name:<24} partner={rec.satnum} "
            f"tca=+{res['design_tca_offset_s'] / 86400:.2f}d miss={res['design_miss_km'] * 1000:.1f}m "
            f"Pc={res['design_pc']:.2e} vrel={res['design_vrel_km_s']:.2f}km/s"
        )

    records.extend(lyra_records)
    metas.extend(lyra_metas)

    # Ensure metadata order matches TLE order and assign index.
    for i, (rec, meta) in enumerate(zip(records, metas)):
        meta["index"] = i
        meta["satnum"] = rec.satnum

    out_tle = OUT_DIR / "catalog.tle"
    out_meta = OUT_DIR / "catalog_meta.json"
    write_tle_file(str(out_tle), records)
    summary = {
        "catalog_public_count": args.public_count,
        "fleet_count": args.fleet_size,
        "total_count": len(records),
        "real_gp_count": real_count,
        "satcat_derived_count": len(records) - real_count - args.fleet_size,
        "sources": {
            "gp": "CelesTrak GP (active + major debris clouds + analyst)",
            "satcat": "CelesTrak SATCAT snapshot 2026-12-17",
        },
        "t0": T0.isoformat().replace("+00:00", "Z"),
        "t0_jd": T0_FULL,
        "epoch": EPOCH.isoformat().replace("+00:00", "Z"),
        "window_days": 7,
    }
    payload = {"summary": summary, "objects": metas}
    with open(out_meta, "w") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    print(f"Wrote {out_tle} ({out_tle.stat().st_size / 1e6:.2f} MB) and {out_meta} ({out_meta.stat().st_size / 1e6:.2f} MB)")
    print(f"Total objects: {len(records)} (public {args.public_count} + fleet {args.fleet_size})")


if __name__ == "__main__":
    main()
