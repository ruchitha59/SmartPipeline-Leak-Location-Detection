"""Flask API and local dashboard server. No sensor simulation is provided."""

from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, redirect, request, send_from_directory
from werkzeug.exceptions import BadRequest

from . import calibration, leak_solver, storage

ROOT = Path(__file__).resolve().parents[1]
RAW_PATH = ROOT / "data" / "raw" / "measurements.jsonl"
EXPERIMENT_PATH = ROOT / "data" / "experiments" / "analysis.jsonl"
CALIBRATION_PATH = Path(os.environ.get("PIPELINE_CALIBRATION", str(Path(__file__).with_name("calibration.json"))))
STALE_AFTER_MS = int(os.environ.get("PIPELINE_STALE_AFTER_MS", "5000"))
MAX_PAIR_SKEW_MS = int(os.environ.get("PIPELINE_MAX_PAIR_SKEW_MS", "1000"))

app = Flask(__name__)
_lock = threading.RLock()
_nodes: dict[str, dict] = {}
_latest: dict = {"analysis_status": "waiting_for_nodes", "leak_detected": None, "timestamp_ms": None}
_last_pair: tuple[int, int] | None = None
_leak_streak = 0
_history: list[dict] = []


def _finite_number(value, name, *, minimum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and float(value) < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return float(value)


def _load_calibration() -> dict:
    return calibration.load(CALIBRATION_PATH)


def _check_payload(payload: dict) -> tuple[str, dict]:
    if not isinstance(payload, dict):
        raise ValueError("JSON body must be an object")
    node_id = payload.get("node_id")
    if node_id not in ("inlet", "outlet"):
        raise ValueError("node_id must be 'inlet' or 'outlet'")
    timestamp = payload.get("timestamp_ms")
    if timestamp is not None and (isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0):
        raise ValueError("timestamp_ms must be a positive epoch-millisecond integer or null")
    if payload.get("clock_synchronized") is True and timestamp is None:
        raise ValueError("synchronized readings require timestamp_ms")
    adc = _finite_number(payload.get("pressure_adc_raw"), "pressure_adc_raw", minimum=0)
    hz = _finite_number(payload.get("flow_hz"), "flow_hz", minimum=0)
    temp = payload.get("temperature_c")
    if temp is not None:
        temp = _finite_number(temp, "temperature_c")
        if not -50 <= temp <= 150:
            raise ValueError("temperature_c outside broad sensor sanity limits (-50..150 C)")
    clean = {"node_id": node_id, "timestamp_ms": timestamp, "clock_synchronized": payload.get("clock_synchronized") is True,
             "pressure_adc_raw": adc, "flow_hz": hz, "temperature_c": temp}
    return node_id, clean


def _calibrated_reading(node: dict, cal: dict) -> dict:
    entry = cal.get("nodes", {}).get(node["node_id"], {})
    ppoints = entry.get("pressure_points", [])
    qpoints = entry.get("flow_points", [])
    pressure = calibration.apply_linear(ppoints, "adc_raw", "pressure_pa", node["pressure_adc_raw"]) if len(ppoints) >= 2 else None
    flow = calibration.apply_linear(qpoints, "hz", "flow_m3_s", node["flow_hz"]) if len(qpoints) >= 2 else None
    if pressure is not None and pressure < 0:
        raise ValueError("calibrated pressure is negative; check zero and calibration points")
    if flow is not None and flow < 0:
        raise ValueError("calibrated flow is negative; check the flow calibration")
    return {"node_id": node["node_id"], "timestamp_ms": node["timestamp_ms"], "clock_synchronized": node["clock_synchronized"],
            "pressure_adc_raw": node["pressure_adc_raw"], "flow_hz": node["flow_hz"], "P": pressure, "Q": flow,
            "T": node["temperature_c"], "received_monotonic": node["received_monotonic"], "received_at": node["received_at"]}


def _evaluate(now_ms: int | None = None) -> dict:
    global _latest, _last_pair, _leak_streak
    try:
        cal = _load_calibration()
    except (ValueError, OSError, TypeError) as exc:
        _latest = {"schema_version": 1, "timestamp_ms": now_ms or int(time.time() * 1000), "source": "LIVE_SENSOR_DATA",
                   "analysis_status": "invalid_calibration_file", "analysis_reason": str(exc),
                   "leak_detected": None, "leak_status": "CALIBRATION_CONFIGURATION_ERROR", "node_status": {}}
        return _latest
    now_mono = time.monotonic()
    try:
        nodes = {name: _calibrated_reading(node, cal) for name, node in _nodes.items()}
    except (ValueError, TypeError, KeyError) as exc:
        _latest = {"schema_version": 1, "timestamp_ms": now_ms or int(time.time() * 1000), "source": "LIVE_SENSOR_DATA",
                   "analysis_status": "invalid_calibrated_reading", "analysis_reason": str(exc),
                   "leak_detected": None, "leak_status": "INVALID_SENSOR_DATA",
                   "node_status": {name: {"connected": (time.monotonic() - node["received_monotonic"]) * 1000 <= STALE_AFTER_MS,
                                            "age_ms": round((time.monotonic() - node["received_monotonic"]) * 1000),
                                            "timestamp_ms": node.get("timestamp_ms"), "clock_synchronized": node.get("clock_synchronized", False)}
                                   for name, node in _nodes.items()}}
        return _latest
    output = {
    "schema_version": 1,
    "timestamp_ms": now_ms or int(time.time() * 1000),
    "source": "LIVE_SENSOR_DATA",
    "node_status": {},
    "P1": None, "P2": None, "Q1": None, "Q2": None, "T": None,
    "raw_pressure_inlet": None,
    "raw_pressure_outlet": None,
    "raw_flow_inlet_hz": None,
    "raw_flow_outlet_hz": None,
    "Q_leak": None,
    "leak_detected": None,
    "leak_status": "WAITING_FOR_DATA",
    "x_est": None,
    "uncertainty_lower": None,
    "uncertainty_upper": None,
    "residual": None,
    "confidence": None,
    "hydraulic": {},
    "analysis_status": "waiting_for_nodes"
}
    for name in ("inlet", "outlet"):
        node = nodes.get(name)
        age = (now_mono - node["received_monotonic"]) * 1000 if node else None
        fresh = node is not None and age <= STALE_AFTER_MS
        output["node_status"][name] = {
            "connected": bool(fresh),
            "age_ms": round(age) if age is not None else None,
            "timestamp_ms": node.get("timestamp_ms") if node else None,
            "clock_synchronized": node.get("clock_synchronized", False) if node else False
        }
        if node:
            output[f"raw_pressure_{name}"] = node.get("pressure_adc_raw")
            output[f"raw_flow_{name}_hz"] = node.get("flow_hz")

    if not all(output["node_status"][n]["connected"] for n in ("inlet", "outlet")):
        output["analysis_status"] = "stale_or_disconnected_node"
        output["leak_status"] = "SENSOR_DISCONNECTED"
        _latest = output
        return output
    inlet, outlet = nodes["inlet"], nodes["outlet"]
    if not inlet["clock_synchronized"] or not outlet["clock_synchronized"] or inlet["timestamp_ms"] is None or outlet["timestamp_ms"] is None:
        output["analysis_status"] = "missing_or_unsynchronized_timestamps"
        output["leak_status"] = "WAITING_FOR_SYNCHRONIZED_DATA"
        _latest = output
        return output
    skew = abs(inlet["timestamp_ms"] - outlet["timestamp_ms"])
    output["timestamp_skew_ms"] = skew
    sample_age = int(time.time() * 1000) - max(inlet["timestamp_ms"], outlet["timestamp_ms"])
    if sample_age > STALE_AFTER_MS or sample_age < -STALE_AFTER_MS:
        output["analysis_status"] = "stale_or_future_sample"
        output["leak_status"] = "STALE_SENSOR_DATA"
        _latest = output
        return output
    if skew > MAX_PAIR_SKEW_MS:
        output["analysis_status"] = "timestamp_skew_exceeded"
        output["leak_status"] = "WAITING_FOR_SYNCHRONIZED_DATA"
        _latest = output
        return output
    pair = (inlet["timestamp_ms"], outlet["timestamp_ms"])
    pair_is_new = _last_pair is None or (pair[0] > _last_pair[0] and pair[1] > _last_pair[1])
    if not pair_is_new:
        # Do not count/re-log the same pair, or reuse one endpoint sample in
        # multiple analysis windows. Keep the last accepted pair visible while
        # the nodes advance to the next synchronized window.
        previous = dict(_latest)
        previous["node_status"] = output["node_status"]
        previous["pair_status"] = "current_pair" if pair == _last_pair else "waiting_for_both_nodes_to_advance"
        _latest = previous
        return previous
    _last_pair = pair
    output.update({"P1": inlet["P"], "P2": outlet["P"], "Q1": inlet["Q"], "Q2": outlet["Q"], "T": inlet["T"]})
    output["timestamp_ms"] = max(inlet["timestamp_ms"], outlet["timestamp_ms"])
    if output["Q1"] is not None and output["Q2"] is not None:
        output["Q_leak"] = output["Q1"] - output["Q2"]
    if any(output[key] is None for key in ("P1", "P2", "Q1", "Q2", "T")):
        output["analysis_status"] = "uncalibrated_or_temperature_unavailable"
        output["leak_status"] = "UNCALIBRATED"
        _latest = output
        return output
    output["timestamp_ms"] = max(inlet["timestamp_ms"], outlet["timestamp_ms"])
    config = cal.get("system", {})
    solution = leak_solver.solve_location(output, config)
    output["analysis_status"] = solution["status"]
    output["analysis_reason"] = solution.get("reason")
    for key in ("x_est", "uncertainty_lower", "uncertainty_upper", "residual", "hydraulic"):
        if key in solution:
            output[key] = solution[key]
    detection = cal.get("detection", {})
    q_tol = detection.get("flow_imbalance_tolerance_m3_s")
    residual_threshold = detection.get("no_leak_residual_threshold_sigma")
    consecutive = detection.get("consecutive_windows")
    detection_residual = None
    if all(config.get(key) is not None for key in ("pipe_length_m", "pipe_diameter_m", "roughness_m", "minor_loss_m", "elevation_difference_m", "sigma_head_m")):
        try:
            from .hydraulic_model import predicted_head_drop, pressure_head, water_properties
            rho, mu = water_properties(float(output["T"]))
            q_avg = (float(output["Q1"]) + float(output["Q2"])) / 2.0
            no_leak = predicted_head_drop(float(config["pipe_length_m"]) / 2.0, float(config["pipe_length_m"]),
                                          float(config["pipe_diameter_m"]), q_avg, q_avg, rho, mu,
                                          float(config["roughness_m"]), float(config["minor_loss_m"]),
                                          float(config["elevation_difference_m"]))
            h_measured = pressure_head(float(output["P1"]), 0.0, float(output["Q1"]), float(config["pipe_diameter_m"]), rho) - pressure_head(
                float(output["P2"]), 0.0, float(output["Q2"]), float(config["pipe_diameter_m"]), rho)
            detection_residual = abs(h_measured - no_leak["head_drop_m"]) / float(config["sigma_head_m"])
        except (ValueError, TypeError, KeyError, ZeroDivisionError):
            detection_residual = None
    output["no_leak_residual_sigma"] = detection_residual
    if q_tol is None or residual_threshold is None or consecutive is None or detection_residual is None:
        output["leak_status"] = "UNCALIBRATED"
        output["leak_detected"] = None
    elif pair_is_new:
        if abs(output["Q_leak"]) > float(q_tol) and detection_residual > float(residual_threshold):
            _leak_streak += 1
        else:
            _leak_streak = 0
        detected = _leak_streak >= int(consecutive)
        output["leak_detected"] = detected
        output["leak_status"] = "LEAK_DETECTED" if detected else "NORMAL"
        storage.append_jsonl(EXPERIMENT_PATH, output)
        _history.append(output)
        del _history[:-500]
    else:
        output["leak_detected"] = _latest.get("leak_detected")
        output["leak_status"] = _latest.get("leak_status", "WAITING_FOR_DATA")
    _latest = output
    return output


@app.get("/")
def home():
    return redirect("/dashboard/templates/")


@app.get("/dashboard/templates/")
def dashboard():
    return send_from_directory(ROOT / "dashboard" / "templates", "index.html")


@app.get("/dashboard/static/<path:filename>")
def dashboard_static(filename):
    return send_from_directory(ROOT / "dashboard" / "static", filename)


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "service": "pipeline-leak-backend", "sensor_source": "live_only"})


@app.post("/api/ingest")
def ingest():
    try:
        name, clean = _check_payload(request.get_json(silent=False))
        clean["received_monotonic"] = time.monotonic()
        clean["received_at"] = storage.iso_utc()
        storage.append_jsonl(RAW_PATH, {k: v for k, v in clean.items() if k != "received_monotonic"})
        with _lock:
            _nodes[name] = clean
            data = _evaluate()
        return jsonify({"accepted": True, "node_id": name, "analysis_status": data["analysis_status"]}), 202
    except (ValueError, TypeError, json.JSONDecodeError, BadRequest) as exc:
        return jsonify({"accepted": False, "error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("ingest failed")
        return jsonify({"accepted": False, "error": "backend processing failure", "detail": str(exc)}), 500


@app.get("/api/latest")
def latest():
    with _lock:
        data = _evaluate()
    return jsonify(data)


@app.get("/api/history")
def history():
    try:
        limit = max(1, min(int(request.args.get("limit", "100")), 500))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    persistent = storage.read_jsonl(EXPERIMENT_PATH, limit)
    return jsonify({"records": persistent[-limit:]})


@app.get("/api/calibration")
def get_calibration():
    try:
        return jsonify(_load_calibration())
    except (ValueError, OSError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 500


@app.post("/api/calibration")
def put_calibration():
    global _leak_streak
    try:
        data = request.get_json(silent=False)
        calibration.validate_calibration(data)
        CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = CALIBRATION_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        temporary.replace(CALIBRATION_PATH)
        _leak_streak = 0
        return jsonify({"saved": True, "path": str(CALIBRATION_PATH), "warning": "Verify calibration against physical measurements before enabling leak assessment."})
    except (ValueError, TypeError, json.JSONDecodeError, OSError, BadRequest) as exc:
        return jsonify({"saved": False, "error": str(exc)}), 400


@app.post("/api/config")
def update_config():
    global _leak_streak
    try:
        payload = request.get_json(silent=False)
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        allowed = {"pipe_length_m", "pipe_diameter_m", "roughness_m", "elevation_difference_m"}
        if set(payload) - allowed:
            raise ValueError("only pipe_length_m, pipe_diameter_m, roughness_m, and elevation_difference_m may be updated here")
        current = _load_calibration()
        system = current.setdefault("system", {})
        for key, value in payload.items():
            if value is None:
                continue
            system[key] = _finite_number(value, key, minimum=0 if key != "elevation_difference_m" else None)
        calibration.validate_calibration(current)
        CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = CALIBRATION_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
        temporary.replace(CALIBRATION_PATH)
        _leak_streak = 0
        return jsonify({"saved": True, "system": system})
    except (ValueError, TypeError, json.JSONDecodeError, OSError, BadRequest) as exc:
        return jsonify({"saved": False, "error": str(exc)}), 400


if __name__ == "__main__":
    app.run(host=os.environ.get("PIPELINE_BIND", "0.0.0.0"), port=int(os.environ.get("PIPELINE_PORT", "5000")), debug=False)
