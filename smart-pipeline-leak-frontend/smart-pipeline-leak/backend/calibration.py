"""Calibration validation and linear sensor transfer fits."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


def fit_line(points: list[dict], x_key: str, y_key: str) -> tuple[float, float]:
    if len(points) < 2:
        raise ValueError("at least two calibration points are required")
    try:
        xs = [float(p[x_key]) for p in points]
        ys = [float(p[y_key]) for p in points]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"calibration points must contain numeric {x_key} and {y_key} values") from exc
    if not all(math.isfinite(v) for v in xs + ys):
        raise ValueError("calibration points must be finite")
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 0:
        raise ValueError("calibration input points must span a nonzero range")
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    return slope, my - slope * mx


def apply_linear(points: list[dict], x_key: str, y_key: str, x: float) -> float:
    slope, intercept = fit_line(points, x_key, y_key)
    lo = min(float(p[x_key]) for p in points)
    hi = max(float(p[x_key]) for p in points)
    if not lo <= x <= hi:
        raise ValueError(f"reading {x} outside calibrated {x_key} span [{lo}, {hi}]")
    return slope * x + intercept


def validate_calibration(data: dict) -> None:
    if not isinstance(data, dict):
        raise ValueError("calibration document must be a JSON object")
    nodes = data.get("nodes", {})
    if not isinstance(nodes, dict):
        raise ValueError("nodes must be a JSON object")
    for node in ("inlet", "outlet"):
        n = nodes.get(node, {})
        if not isinstance(n, dict):
            raise ValueError(f"nodes.{node} must be a JSON object")
        for field, xk, yk in (("pressure_points", "adc_raw", "pressure_pa"), ("flow_points", "hz", "flow_m3_s")):
            pts = n.get(field, [])
            if not isinstance(pts, list):
                raise ValueError(f"nodes.{node}.{field} must be a list")
            if pts:
                fit_line(pts, xk, yk)
                if field == "pressure_points" and any(float(p[yk]) < 0 for p in pts):
                    raise ValueError(f"{node}.{field} pressure must be non-negative gauge pressure")
                if field == "flow_points" and any(float(p[yk]) < 0 for p in pts):
                    raise ValueError(f"{node}.{field} flow must be non-negative")
    system = data.get("system", {})
    if not isinstance(system, dict):
        raise ValueError("system must be a JSON object")
    for key in ("pipe_length_m", "pipe_diameter_m", "sigma_head_m"):
        value = system.get(key)
        if value is not None and (not math.isfinite(float(value)) or float(value) <= 0):
            raise ValueError(f"system.{key} must be positive and finite")
    for key in ("roughness_m", "minor_loss_m"):
        value = system.get(key)
        if value is not None and (not math.isfinite(float(value)) or float(value) < 0):
            raise ValueError(f"system.{key} must be non-negative and finite")
    step = system.get("grid_step_m")
    if step is not None and (not math.isfinite(float(step)) or float(step) <= 0):
        raise ValueError("system.grid_step_m must be positive and finite")
    detection = data.get("detection", {})
    if not isinstance(detection, dict):
        raise ValueError("detection must be a JSON object")
    tol = detection.get("flow_imbalance_tolerance_m3_s")
    if tol is not None and (not math.isfinite(float(tol)) or float(tol) < 0):
        raise ValueError("detection.flow_imbalance_tolerance_m3_s must be non-negative")
    windows = detection.get("consecutive_windows")
    if windows is not None and (isinstance(windows, bool) or not isinstance(windows, int) or windows < 1):
        raise ValueError("detection.consecutive_windows must be a positive integer")
    threshold = detection.get("no_leak_residual_threshold_sigma")
    if threshold is not None and (not math.isfinite(float(threshold)) or float(threshold) < 0):
        raise ValueError("detection.no_leak_residual_threshold_sigma must be non-negative and finite")

    flow_state = data.get("flow_state", {})
    if not isinstance(flow_state, dict):
        raise ValueError("flow_state must be a JSON object")
    for key in ("zero_flow_hz_max", "leak_min_difference_hz", "leak_min_ratio"):
        value = flow_state.get(key)
        if key in flow_state and (isinstance(value, bool) or not isinstance(value, (int, float)) or
                                  not math.isfinite(float(value)) or float(value) < 0):
            raise ValueError(f"flow_state.{key} must be non-negative and finite")
    if "leak_min_ratio" in flow_state and float(flow_state["leak_min_ratio"]) < 1:
        raise ValueError("flow_state.leak_min_ratio must be >= 1")
    for key, minimum in (("idle_after_ms", 5000), ("leak_confirmation_ms", 1),
                         ("leak_confirm_samples", 1),
                         ("normal_confirm_samples", 1), ("clear_confirm_samples", 1)):
        value = flow_state.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < minimum):
            raise ValueError(f"flow_state.{key} must be an integer >= {minimum}")
    location = flow_state.get("estimated_leak_location_m")
    if location is not None and (not math.isfinite(float(location)) or float(location) < 0):
        raise ValueError("flow_state.estimated_leak_location_m must be non-negative and finite")
    variation = flow_state.get("estimated_leak_location_variation_m")
    if variation is not None and (isinstance(variation, bool) or not isinstance(variation, (int, float)) or
                                  not math.isfinite(float(variation)) or float(variation) < 0):
        raise ValueError("flow_state.estimated_leak_location_variation_m must be non-negative and finite")
    pressure_limit = flow_state.get("idle_pressure_max_pa")
    if pressure_limit is not None and (not math.isfinite(float(pressure_limit)) or float(pressure_limit) < 0):
        raise ValueError("flow_state.idle_pressure_max_pa must be non-negative and finite")


def load(path: Path) -> dict:
    if not path.exists():
        return {"nodes": {"inlet": {}, "outlet": {}}, "system": {}, "detection": {}}
    value = json.loads(path.read_text(encoding="utf-8"))
    validate_calibration(value)
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description="Fit raw calibration point files into sensor slopes and intercepts")
    parser.add_argument("input", type=Path, help="JSON containing nodes.inlet/outlet pressure_points and flow_points")
    parser.add_argument("--output", type=Path, default=Path("backend/calibration.json"))
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    validate_calibration(data)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Validated calibration saved to {args.output}. Verify every point and system parameter before use.")


if __name__ == "__main__":
    main()
