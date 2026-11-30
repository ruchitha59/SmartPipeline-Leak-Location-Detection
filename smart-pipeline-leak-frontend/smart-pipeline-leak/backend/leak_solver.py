"""Leak-location scoring and explicit observability guards."""

from __future__ import annotations

import math

from .hydraulic_model import predicted_head_drop, pressure_head


def solve_location(measurement: dict, config: dict) -> dict:
    """Minimize one normalized, candidate-dependent pressure-head residual.

    J(x) = ((DeltaH_measured - DeltaH_predicted(x)) / sigma_H)^2.
    sigma_H is a calibrated combined standard uncertainty in metres of head.
    Flow imbalance is a separate detection/quality diagnostic: the PRD's eQ
    lacks an x-dependent flow prediction and is therefore constant in x.
    """
    required_m = ("P1", "P2", "Q1", "Q2", "T")
    if any(measurement.get(k) is None for k in required_m):
        return {"status": "unavailable", "reason": "missing synchronized measurements"}
    required_c = ("pipe_length_m", "pipe_diameter_m", "roughness_m", "minor_loss_m", "elevation_difference_m", "sigma_head_m")
    if any(config.get(k) is None for k in required_c):
        return {"status": "uncalibrated", "reason": "required hydraulic parameters or combined head uncertainty are not configured"}

    try:
        from .hydraulic_model import water_properties
        rho, mu = water_properties(float(measurement["T"]))
        length = float(config["pipe_length_m"])
        diameter = float(config["pipe_diameter_m"])
        sigma_h = float(config["sigma_head_m"])
        if sigma_h <= 0 or not math.isfinite(sigma_h):
            return {"status": "uncalibrated", "reason": "sigma_head_m must be a positive calibrated standard uncertainty"}
        # Compare measured pressure/velocity head (excluding z) with the PRD
        # right-hand side, which carries the elevation difference explicitly.
        # This avoids counting elevation twice because the PRD also defines H
        # as including z in its preceding subsection.
        h1 = pressure_head(float(measurement["P1"]), 0.0, float(measurement["Q1"]), diameter, rho)
        h2 = pressure_head(float(measurement["P2"]), 0.0, float(measurement["Q2"]), diameter, rho)
        measured = h1 - h2
        n = max(10, int(math.ceil(length / float(config.get("grid_step_m", 0.001)))))
        xs = [length * i / n for i in range(n + 1)]
        scores = []
        details = []
        for x in xs:
            p = predicted_head_drop(x, length, diameter, float(measurement["Q1"]), float(measurement["Q2"]), rho, mu,
                                    float(config["roughness_m"]), float(config["minor_loss_m"]),
                                    float(config["elevation_difference_m"]))
            r = (measured - p["head_drop_m"]) / sigma_h
            scores.append(r * r)
            details.append((r, p))
        best = min(range(len(xs)), key=scores.__getitem__)
        if best == 0 or best == len(xs) - 1:
            return {"status": "unidentifiable", "reason": "best fit lies on a search boundary; measurements do not localize the leak within the pipe"}
        span = max(scores) - min(scores)
        if span < 1e-6:
            return {"status": "unidentifiable", "reason": "location objective is effectively flat across the pipe"}
        # Profile-likelihood interval for one parameter under a Gaussian,
        # correctly calibrated sigma_H assumption: Delta chi-square <= 1.
        inside = [xs[i] for i, score in enumerate(scores) if score <= scores[best] + 1.0]
        if not inside or (inside[0] == 0.0 and inside[-1] == length):
            return {"status": "unidentifiable", "reason": "uncertainty interval spans the full pipe"}
        r, d = details[best]
        return {
            "status": "estimated_unvalidated", "x_est": xs[best], "uncertainty_lower": inside[0],
            "uncertainty_upper": inside[-1], "objective": scores[best], "residual": abs(r),
            "hydraulic": {"reynolds_number": (d["re1"] + d["re2"]) / 2.0,
                          "velocity_m_s": (d["v1_m_s"] + d["v2_m_s"]) / 2.0,
                          "friction_factor": (d["f1"] + d["f2"]) / 2.0,
                          "pressure_head_m": measured, "pressure_difference_pa": float(measurement["P1"]) - float(measurement["P2"])},
            "rho_kg_m3": rho, "mu_pa_s": mu,
        }
    except (ValueError, TypeError, OverflowError) as exc:
        return {"status": "invalid_model_input", "reason": str(exc)}
