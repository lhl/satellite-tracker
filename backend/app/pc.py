"""Conjunction probability of collision (Pc) modelling.

The model follows the standard 2-D encounter-plane formulation:

* each object carries a position covariance expressed in its local
  radial / along-track / cross-track (RTN) frame;
* the two covariances are added in ECI and projected onto the B-plane
  perpendicular to the relative velocity at TCA;
* the hard-body radius is a circle centred on the origin and Pc is the
  integral of the 2-D Gaussian over that circle.

The TLE covariance growth rates are deliberately explicit and centralised so
an operator can replace them with their own CDM/OD covariance.  LYRA satellites
use the tighter orbit-determination budget of an operator-owned spacecraft.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# Metres -> kilometres helper for covariance model definitions.
M2KM = 1.0e-3
KM2M = 1.0e3


@dataclass(frozen=True)
class CovarianceModel:
    """1-sigma RTN position uncertainty growth for one object class."""

    sigma_r_m: float
    sigma_t_m: float
    sigma_n_m: float
    growth_r_m_per_hr: float
    growth_t_m_per_hr: float
    growth_n_m_per_hr: float

    def sigmas_m(self, age_hours: float) -> tuple[float, float, float]:
        age = max(0.0, float(age_hours))
        return (
            self.sigma_r_m + self.growth_r_m_per_hr * age,
            self.sigma_t_m + self.growth_t_m_per_hr * age,
            self.sigma_n_m + self.growth_n_m_per_hr * age,
        )


# Public TLE catalogue: a few hundred metres of along-track growth per day.
CATALOG_COVARIANCE = CovarianceModel(
    sigma_r_m=30.0,
    sigma_t_m=60.0,
    sigma_n_m=30.0,
    growth_r_m_per_hr=0.20,
    growth_t_m_per_hr=2.00,
    growth_n_m_per_hr=0.50,
)

# Operator-owned LYRA fleet: precise orbit determination and fresh ephemerides.
FLEET_COVARIANCE = CovarianceModel(
    sigma_r_m=10.0,
    sigma_t_m=20.0,
    sigma_n_m=10.0,
    growth_r_m_per_hr=0.05,
    growth_t_m_per_hr=0.30,
    growth_n_m_per_hr=0.05,
)


def rtn_basis(r: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return unit vectors (radial, along-track, cross-track) in ECI."""
    r = np.asarray(r, dtype=float)
    v = np.asarray(v, dtype=float)
    r_hat = r / np.linalg.norm(r)
    n_hat = np.cross(r, v)
    n_hat = n_hat / np.linalg.norm(n_hat)
    t_hat = np.cross(n_hat, r_hat)
    return r_hat, t_hat, n_hat


def rtn_covariance_km2(r: np.ndarray, v: np.ndarray, sigmas_m: tuple[float, float, float]) -> np.ndarray:
    """Covariance matrix in ECI (km^2) from RTN 1-sigma values in metres."""
    sr, st, sn = (s * M2KM for s in sigmas_m)
    r_hat, t_hat, n_hat = rtn_basis(r, v)
    return (
        (sr * sr) * np.outer(r_hat, r_hat)
        + (st * st) * np.outer(t_hat, t_hat)
        + (sn * sn) * np.outer(n_hat, n_hat)
    )


def combined_covariance_km2(
    r1: np.ndarray,
    v1: np.ndarray,
    r2: np.ndarray,
    v2: np.ndarray,
    age1_hours: float,
    age2_hours: float,
    fleet1: bool = False,
    fleet2: bool = False,
    model1: CovarianceModel | None = None,
    model2: CovarianceModel | None = None,
) -> np.ndarray:
    c1 = model1 or (FLEET_COVARIANCE if fleet1 else CATALOG_COVARIANCE)
    c2 = model2 or (FLEET_COVARIANCE if fleet2 else CATALOG_COVARIANCE)
    return rtn_covariance_km2(r1, v1, c1.sigmas_m(age1_hours)) + rtn_covariance_km2(
        r2, v2, c2.sigmas_m(age2_hours)
    )


def b_plane_basis(v_rel: np.ndarray) -> np.ndarray:
    """Return a 3x2 matrix whose columns span the encounter (B) plane."""
    vh = np.asarray(v_rel, dtype=float)
    vh = vh / np.linalg.norm(vh)
    ref = np.array([1.0, 0.0, 0.0]) if abs(vh[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(vh, ref)
    e1 = e1 / np.linalg.norm(e1)
    e2 = np.cross(vh, e1)
    return np.column_stack([e1, e2])


def hard_body_radius_km(rcs1_m2: float | None, rcs2_m2: float | None, *, fleet1: bool = False, fleet2: bool = False) -> float:
    """Effective collision cross-section radius (sum of two object radii).

    Radar cross-section is converted to an equivalent sphere radius with a
    conservative physical floor for payloads (2 m) and debris (1 m) when the
    catalogue RCS is small or missing.
    """

    def radius(rcs: float | None, fleet: bool) -> float:
        if fleet:
            return max(2.0, math.sqrt(max(float(rcs or 2.0), 0.01) / math.pi))
        if rcs is None or rcs <= 0:
            return 2.0
        return max(1.0, math.sqrt(float(rcs) / math.pi))

    return (radius(rcs1_m2, fleet1) + radius(rcs2_m2, fleet2)) * M2KM


# Polar Gauss-Legendre quadrature on the unit disk.  Integrals over a disk of
# radius R are computed by scaling the radial nodes and the area weights by R^2.
def _disk_quadrature(n_r: int = 18, n_theta: int = 32) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    xi, wi = np.polynomial.legendre.leggauss(n_r)
    rho = 0.5 * (xi + 1.0)  # [0, 1]
    wr = 0.5 * wi
    eta, weta = np.polynomial.legendre.leggauss(n_theta)
    theta = math.pi * (eta + 1.0)  # [0, 2pi]
    wtheta = math.pi * weta
    rr, tt = np.meshgrid(rho, theta, indexing="ij")
    ww = np.outer(wr, wtheta) * rr
    ux = (rr * np.cos(tt)).ravel()
    uy = (rr * np.sin(tt)).ravel()
    weights = ww.ravel()  # integrates f over unit disk with area element
    return ux, uy, weights


_UX, _UY, _UW = _disk_quadrature()


def probability_of_collision(
    r_rel_km: np.ndarray,
    v_rel_km_s: np.ndarray,
    cov_combined_km2: np.ndarray,
    hbr_km: float,
) -> float:
    """Exact 2-D Gaussian disk integral for one conjunction event."""
    if hbr_km <= 0:
        return 0.0
    B = b_plane_basis(v_rel_km_s)
    C2 = B.T @ cov_combined_km2 @ B
    # Regularise tiny numerical asymmetry.
    C2 = 0.5 * (C2 + C2.T)
    det = float(np.linalg.det(C2))
    if det <= 0 or not math.isfinite(det):
        return 0.0
    d = B.T @ np.asarray(r_rel_km, dtype=float)
    inv = np.linalg.inv(C2)
    X = _UX * hbr_km - d[0]
    Y = _UY * hbr_km - d[1]
    q = inv[0, 0] * X * X + 2.0 * inv[0, 1] * X * Y + inv[1, 1] * Y * Y
    density = np.exp(-0.5 * q) / (2.0 * math.pi * math.sqrt(det))
    return float(np.sum(_UW * density) * (hbr_km * hbr_km))


def probability_of_collision_batch(
    r_rel_km: np.ndarray,
    v_rel_km_s: np.ndarray,
    cov_combined_km2: np.ndarray,
    hbr_km: np.ndarray,
    batch_size: int = 2048,
) -> np.ndarray:
    """Vectorised Pc for arrays of events (E, 3) / (E, 3, 3) / (E,)."""
    r_rel = np.asarray(r_rel_km, dtype=float)
    v_rel = np.asarray(v_rel_km_s, dtype=float)
    cov = np.asarray(cov_combined_km2, dtype=float)
    hbr = np.asarray(hbr_km, dtype=float)
    n = r_rel.shape[0]
    out = np.zeros(n, dtype=float)
    for start in range(0, n, batch_size):
        sl = slice(start, min(start + batch_size, n))
        rr = r_rel[sl]
        vv = v_rel[sl]
        cc = cov[sl]
        hh = hbr[sl]
        vh = vv / np.linalg.norm(vv, axis=1, keepdims=True)
        ref = np.zeros_like(vh)
        mask = np.abs(vh[:, 0]) < 0.9
        ref[mask, 0] = 1.0
        ref[~mask, 1] = 1.0
        e1 = np.cross(vh, ref)
        e1 /= np.linalg.norm(e1, axis=1, keepdims=True)
        e2 = np.cross(vh, e1)
        # B (E, 3, 2)
        B = np.stack([e1, e2], axis=2)
        C2 = np.einsum("eij,eik,ekl,elm->ejm", B, np.eye(3)[None, :, :], cc, B) if False else np.einsum(
            "eai,eab,ebj->eij", B, cc, B
        )
        det = C2[:, 0, 0] * C2[:, 1, 1] - C2[:, 0, 1] * C2[:, 1, 0]
        inv00 = C2[:, 1, 1] / det
        inv11 = C2[:, 0, 0] / det
        inv01 = -C2[:, 0, 1] / det
        d = np.einsum("eai,ea->ei", B, rr)
        X = hh[:, None] * _UX[None, :] - d[:, 0:1]
        Y = hh[:, None] * _UY[None, :] - d[:, 1:2]
        q = inv00[:, None] * X * X + 2.0 * inv01[:, None] * X * Y + inv11[:, None] * Y * Y
        density = np.exp(-0.5 * q) / (2.0 * math.pi * np.sqrt(np.maximum(det, 1e-30)))[:, None]
        val = np.sum(density * _UW[None, :], axis=1) * hh * hh
        val[(det <= 0) | (hh <= 0) | ~np.isfinite(val)] = 0.0
        out[sl] = val
    return out


def pc_risk_band(pc: float) -> str:
    if pc >= 1e-3:
        return "critical"
    if pc >= 1e-4:
        return "high"
    if pc >= 1e-5:
        return "elevated"
    if pc >= 1e-6:
        return "moderate"
    return "low"
