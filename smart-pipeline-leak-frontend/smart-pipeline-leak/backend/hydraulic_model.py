"""Hydraulic calculations for water in a constant-diameter test pipe.

All pressures are Pa, flow rates m^3/s, lengths m, temperature degC.
The model deliberately rejects the transitional Reynolds range rather than
silently choosing an unvalidated friction-factor correlation there.
"""

from __future__ import annotations

import math

G = 9.80665


def water_properties(temperature_c: float) -> tuple[float, float]:
    """Return density [kg/m^3] and dynamic viscosity [Pa s] for 0-100 C.

    Density uses the Kell pure-water correlation at atmospheric pressure;
    viscosity uses the Vogel correlation. This is an approximation, not a
    substitute for water-quality or pressure-specific property data.
    """
    if not math.isfinite(temperature_c) or not 0.0 <= temperature_c <= 100.0:
        raise ValueError("water temperature must be finite and within 0..100 C")
    t = temperature_c
    rho = 1000.0 * (1.0 - ((t + 288.9414) / (508929.2 * (t + 68.12963))) * (t - 3.9863) ** 2)
    mu = 2.414e-5 * 10.0 ** (247.8 / (t + 133.15))
    return rho, mu


def pipe_area(diameter_m: float) -> float:
    if not math.isfinite(diameter_m) or diameter_m <= 0:
        raise ValueError("pipe diameter must be positive and finite")
    return math.pi * diameter_m * diameter_m / 4.0


def velocity(flow_m3_s: float, diameter_m: float) -> float:
    if not math.isfinite(flow_m3_s) or flow_m3_s < 0:
        raise ValueError("flow must be non-negative and finite")
    return flow_m3_s / pipe_area(diameter_m)


def reynolds_number(flow_m3_s: float, diameter_m: float, density_kg_m3: float, viscosity_pa_s: float) -> float:
    if density_kg_m3 <= 0 or viscosity_pa_s <= 0:
        raise ValueError("density and viscosity must be positive")
    return density_kg_m3 * velocity(flow_m3_s, diameter_m) * diameter_m / viscosity_pa_s


def friction_factor(reynolds: float, roughness_m: float, diameter_m: float) -> float:
    if not math.isfinite(reynolds) or reynolds <= 0:
        raise ValueError("Reynolds number must be positive and finite")
    if not math.isfinite(roughness_m) or roughness_m < 0:
        raise ValueError("roughness must be non-negative and finite")
    if diameter_m <= 0 or roughness_m / diameter_m >= 0.05:
        raise ValueError("invalid diameter/roughness combination")
    if reynolds <= 2300.0:
        return 64.0 / reynolds
    if reynolds < 4000.0:
        raise ValueError("transitional Reynolds range (2300..4000) requires an experimentally validated model")

    # Solve Colebrook-White in y=1/sqrt(f) with a bracketed bisection.
    def residual(y: float) -> float:
        return y + 2.0 * math.log10(roughness_m / (3.7 * diameter_m) + 2.51 * y / reynolds)

    low, high = 1.0, 20.0
    if residual(low) * residual(high) > 0:
        raise ValueError("Colebrook equation could not be bracketed")
    for _ in range(100):
        mid = (low + high) / 2.0
        if residual(mid) > 0:
            high = mid
        else:
            low = mid
    y = (low + high) / 2.0
    return 1.0 / (y * y)


def pressure_head(pressure_pa: float, elevation_m: float, flow_m3_s: float, diameter_m: float, density_kg_m3: float) -> float:
    if not all(math.isfinite(v) for v in (pressure_pa, elevation_m, density_kg_m3)) or density_kg_m3 <= 0:
        raise ValueError("invalid pressure-head input")
    v = velocity(flow_m3_s, diameter_m)
    return pressure_pa / (density_kg_m3 * G) + elevation_m + v * v / (2.0 * G)


def predicted_head_drop(
    x_m: float, length_m: float, diameter_m: float, q1_m3_s: float, q2_m3_s: float,
    rho_kg_m3: float, mu_pa_s: float, roughness_m: float, minor_loss_m: float,
    elevation_difference_m: float,
) -> dict[str, float]:
    if not (0.0 <= x_m <= length_m) or length_m <= 0:
        raise ValueError("candidate location must lie within a positive pipe length")
    v1 = velocity(q1_m3_s, diameter_m)
    v2 = velocity(q2_m3_s, diameter_m)
    re1 = reynolds_number(q1_m3_s, diameter_m, rho_kg_m3, mu_pa_s)
    re2 = reynolds_number(q2_m3_s, diameter_m, rho_kg_m3, mu_pa_s)
    f1 = friction_factor(re1, roughness_m, diameter_m)
    f2 = friction_factor(re2, roughness_m, diameter_m)
    drop = (
        f1 * (x_m / diameter_m) * (v1 * v1 / (2.0 * G))
        + f2 * ((length_m - x_m) / diameter_m) * (v2 * v2 / (2.0 * G))
        + minor_loss_m + elevation_difference_m
    )
    return {"head_drop_m": drop, "v1_m_s": v1, "v2_m_s": v2, "re1": re1, "re2": re2, "f1": f1, "f2": f2}
