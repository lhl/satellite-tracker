"""Two-Line Element parsing and formatting utilities.

The catalog is stored as standard 3-line TLE records.  The writer below is
used when we synthesise catalog entries from SATCAT metadata and when the burn
planner produces a post-maneuver element set.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from sgp4.api import WGS72, Satrec, jday

MU_EARTH = 398600.4418  # km^3 / s^2
R_EARTH = 6378.137  # km


def tle_checksum(line: str) -> int:
    total = 0
    for ch in line[:68]:
        if ch.isdigit():
            total += int(ch)
        elif ch == "-":
            total += 1
    return total % 10


def _with_checksum(line68: str) -> str:
    assert len(line68) == 68, (len(line68), line68)
    return line68 + str(tle_checksum(line68))


def format_bstar(value: float) -> str:
    """Format a drag term into the 8-column TLE assumed-decimal notation."""
    if value == 0 or not math.isfinite(value):
        return " 00000+0"
    sign = "-" if value < 0 else " "
    value = abs(value)
    exponent = int(math.floor(math.log10(value))) + 1
    mantissa = value / (10.0**exponent)
    # TLE stores five significant digits with the decimal before the first.
    digits = int(round(mantissa * 1e5))
    if digits >= 100000:
        digits //= 10
        exponent += 1
    if exponent < -9:
        return " 00000+0"
    exp_sign = "+" if exponent >= 0 else "-"
    return f"{sign}{digits:05d}{exp_sign}{abs(exponent)}"


def format_ndot(value: float) -> str:
    """Format the first derivative of mean motion (10 columns)."""
    if value == 0:
        return " .00000000"
    sign = "-" if value < 0 else " "
    v = abs(value)
    s = f"{v:.8f}"  # 0.00000430
    if s.startswith("0."):
        s = s[1:]
    # TLE uses " .00000430" / "-.00000430"
    return f"{sign}{s}"[:10].ljust(10)


def format_nddot(value: float) -> str:
    return format_bstar(value) if value else " 00000+0"


def format_tle(
    *,
    norad_id: int,
    name: str,
    epoch_year: int,
    epoch_day: float,
    inclination_deg: float,
    raan_deg: float,
    eccentricity: float,
    argp_deg: float,
    mean_anomaly_deg: float,
    mean_motion_rev_day: float,
    bstar: float = 0.0,
    ndot: float = 0.0,
    intl_designator: str = "",
    rev_number: int = 0,
    element_set: int = 999,
) -> tuple[str, str, str]:
    """Return a (name, line1, line2) TLE triple with valid checksums."""
    name_line = name.upper()[:24].ljust(24)
    if len(str(norad_id)) > 5:
        raise ValueError("TLE format supports 5-digit NORAD catalog numbers")
    desig = (intl_designator or "").upper().ljust(8)[:8]
    yy = epoch_year % 100
    l1 = (
        f"1 {norad_id:05d}U {desig} {yy:02d}{epoch_day:012.8f} "
        f"{format_ndot(ndot)} {format_nddot(0.0)} {format_bstar(bstar)} 0 "
        f"{element_set:4d}"
    )
    l1 = _with_checksum(l1[:68])
    e_field = int(round(max(0.0, min(0.9999999, eccentricity)) * 1e7))
    l2 = (
        f"2 {norad_id:05d} {inclination_deg:8.4f} {raan_deg % 360:8.4f} "
        f"{e_field:07d} {argp_deg % 360:8.4f} {mean_anomaly_deg % 360:8.4f} "
        f"{mean_motion_rev_day:11.8f}{rev_number:5d}"
    )
    l2 = _with_checksum(l2[:68])
    return name_line, l1, l2


@dataclass(frozen=True)
class TleRecord:
    name: str
    line1: str
    line2: str
    satnum: int


def parse_tle_lines(lines: Iterable[str]) -> list[TleRecord]:
    """Parse loose TLE text, ignoring wrappers, blank lines and junk."""
    clean = [ln.rstrip("\r\n") for ln in lines]
    records: list[TleRecord] = []
    i = 0
    while i < len(clean):
        ln = clean[i]
        if (
            ln.startswith("1 ")
            and len(ln) >= 69
            and i + 1 < len(clean)
            and clean[i + 1].startswith("2 ")
            and len(clean[i + 1]) >= 69
        ):
            name = clean[i - 1].strip() if i > 0 else ""
            if not name or name.startswith(("Title:", "URL Source:", "Markdown Content:", "http")):
                name = "UNKNOWN"
            try:
                satnum = int(ln[2:7])
            except ValueError:
                i += 1
                continue
            records.append(TleRecord(name=name[:24], line1=ln[:69], line2=clean[i + 1][:69], satnum=satnum))
            i += 2
            continue
        i += 1
    return records


def load_tle_file(path: str) -> list[TleRecord]:
    with open(path, "r", errors="ignore") as fh:
        return parse_tle_lines(fh)


def split_tle_file(path: str) -> tuple[list[str], list[str], list[str]]:
    records = load_tle_file(path)
    return [r.name for r in records], [r.line1 for r in records], [r.line2 for r in records]


def write_tle_file(path: str, records: Iterable[TleRecord]) -> None:
    with open(path, "w") as fh:
        for rec in records:
            fh.write(f"{rec.name[:24].ljust(24)}\n{rec.line1}\n{rec.line2}\n")


def modify_tle_mean_motion(
    line1: str,
    line2: str,
    *,
    delta_mean_motion_rev_day: float,
    burn_jd: float,
    epoch_jd: float,
) -> tuple[str, str]:
    """Return a TLE with a tangential burn's mean-motion change applied.

    ``burn_jd`` is the impulse epoch.  Mean anomaly at epoch is shifted so the
    satellite's mean longitude is continuous at the burn epoch, then the new
    mean motion acts for all later times.  This is the standard first-order
    mapping from an along-track delta-v to a TLE element update:

        delta_n / n = -3 * delta_v_t / v

    The caller supplies ``delta_mean_motion_rev_day`` directly so that radial,
    normal and combined maneuvers can be represented by their equivalent
    along-track element change.
    """
    old_n = float(line2[52:63])
    new_n = old_n + delta_mean_motion_rev_day
    if new_n <= 0.05:
        raise ValueError("resulting mean motion is invalid")
    old_m = float(line2[43:51])
    # Mean motion is rev/day; convert elapsed time to days.
    days = burn_jd - epoch_jd
    # Preserve mean anomaly at the burn epoch: M_b = M0 + n * 360 * days.
    new_m = (old_m + (old_n - new_n) * 360.0 * days) % 360.0
    # Rebuild line 2 with new mean motion and mean anomaly.
    l2_68 = (
        f"2 {line2[2:7]} {line2[8:16]} {line2[17:25]} {line2[26:33]} "
        f"{line2[34:42]} {new_m:8.4f} {new_n:11.8f}{line2[63:68]}"
    )
    l2 = _with_checksum(l2_68[:68])
    return line1, l2


def tle_to_satrec(line1: str, line2: str) -> Satrec:
    return Satrec.twoline2rv(line1, line2, WGS72)


def jd_from_datetime(dt: datetime) -> tuple[float, float]:
    dt = dt.astimezone(timezone.utc)
    return jday(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second + dt.microsecond / 1e6)


def datetime_from_jd(jd: float) -> datetime:
    # Fliegel-Van Flandern style inverse for Julian date -> UTC datetime.
    jd = jd + 0.5
    z = int(math.floor(jd))
    f = jd - z
    if z < 2299161:
        a = z
    else:
        alpha = int((z - 1867216.25) / 36524.25)
        a = z + 1 + alpha - alpha // 4
    b = a + 1524
    c = int((b - 122.1) / 365.25)
    d = int(365.25 * c)
    e = int((b - d) / 30.6001)
    day = b - d - int(30.6001 * e) + f
    month = e - 1 if e < 14 else e - 13
    year = c - 4716 if month > 2 else c - 4715
    day_int = int(day)
    frac = day - day_int
    secs = frac * 86400.0
    hour = int(secs // 3600)
    minute = int((secs - hour * 3600) // 60)
    second = secs - hour * 3600 - minute * 60
    return datetime(year, month, day_int, hour, minute, int(second), int((second % 1) * 1e6), tzinfo=timezone.utc)


def gmst_rad(jd_ut1: float) -> float:
    """IAU 1982 GMST (radians) adequate for visualisation rotation."""
    t = (jd_ut1 - 2451545.0) / 36525.0
    sec = (
        67310.54841
        + (876600.0 * 3600.0 + 8640184.812866) * t
        + 0.093104 * t * t
        - 6.2e-6 * t * t * t
    )
    return math.radians((sec / 240.0) % 360.0)


def tle_epoch_jd(line1: str) -> float:
    """Julian date (UTC approximation) of a TLE epoch."""
    yy = int(line1[18:20])
    year = 2000 + yy if yy < 57 else 1900 + yy
    day = float(line1[20:32])
    jd, fr = jday(year, 1, 1, 0, 0, 0)
    return jd + fr + (day - 1.0)
