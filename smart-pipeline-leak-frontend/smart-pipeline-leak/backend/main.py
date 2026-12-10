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
from .flow_state import DEFAULT_FLOW_STATE, FlowStateMachine

ROOT = Path(__file__).resolve().parents[1]
RAW_PATH = ROOT / "data" / "raw" / "measurements.jsonl"
EXPERIMENT_PATH = ROOT / "data" / "experiments" / "analysis.jsonl"
CALIBRATION_PATH = Path(os.environ.get("PIPELINE_CALIBRATION", str(Path(__file__).with_name("calibration.json"))))
STALE_AFTER_MS = int(os.environ.get("PIPELINE_STALE_AFTER_MS", "5000"))
MAX_PAIR_SKEW_MS = int(os.environ.get("PIPELINE_MAX_PAIR_SKEW_MS", "1000"))
TEMPERATURE_STALE_AFTER_MS = int(os.environ.get("PIPELINE_TEMPERATURE_STALE_AFTER_MS", "5000"))

app = Flask(__name__)
_lock = threading.RLock()
_nodes: dict[str, dict] = {}
_latest: dict = {"analysis_status": "waiting_for_nodes", "leak_detected": None, "timestamp_ms": None}
_last_pair: tuple[int, int] | None = None
_leak_streak = 0
_history: list[dict] = []
_flow_state_machine = FlowStateMachine()


def _apply_flow_state(output: dict, result: dict, *, persist_events=True, apply_decision=True) -> None:
    """Expose pattern state and persist only its state-transition events."""
    output.update({key: result[key] for key in (
        "flow_state", "flow_state_label", "flow_difference_hz", "detection_timestamp_ms",
        "flow_rule_leak_detected", "detection_method", "flow_location_interval_lower",
        "flow_location_interval_upper", "location_clamped_to_pipe"
    ) if key in result})
    output["flow_rule_leak_detected"] = result.get("leak_detected")
    output["flow_evaluation"] = result.get("flow_state_label", "Sensor / data unavailable")
    if persist_events:
        events = result.get("events") or ([result["event"]] if result.get("event") else [])
        for event in events:
            storage.append_jsonl(EXPERIMENT_PATH, event)
        if events:
            output["new_events"] = events

    state = result.get("flow_state")
    if not apply_decision:
        return
    if state == "LEAK_DETECTED":
        output["leak_detected"] = True
        output["leak_status"] = "LEAK_DETECTED"
        output["x_est"] = result.get("x_est", DEFAULT_FLOW_STATE["estimated_leak_location_m"])
        output["confidence"] = None
        output["detection_method"] = "flow_pattern_rule"
    elif state == "NORMAL_FLOW":
        output["leak_detected"] = False
        output["leak_status"] = "NORMAL_FLOW"
        output["x_est"] = None
        output["uncertainty_lower"] = None
        output["uncertainty_upper"] = None
        output["detection_method"] = "flow_pattern_state"
    elif state == "NO_WATER_FLOW":
        output["leak_detected"] = False
        output["leak_status"] = "NO_WATER_FLOW"
        output["x_est"] = None
        output["uncertainty_lower"] = None
        output["uncertainty_upper"] = None
        output["detection_method"] = "flow_pattern_state"
    elif state == "CALCULATING":
        output["leak_detected"] = None
        output["leak_status"] = "CALCULATING"
        output["x_est"] = None
        output["uncertainty_lower"] = None
        output["uncertainty_upper"] = None


def _mark_flow_unavailable(output: dict) -> None:
    _apply_flow_state(output, _flow_state_machine.unavailable())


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
    temp_age = payload.get("temperature_age_ms")
    if temp_age is not None and (isinstance(temp_age, bool) or not isinstance(temp_age, int) or temp_age < 0):
        raise ValueError("temperature_age_ms must be a non-negative integer or null")
    temp_connected = payload.get("temperature_sensor_connected")
    if temp_connected is not None and not isinstance(temp_connected, bool):
        raise ValueError("temperature_sensor_connected must be a boolean or null")
    clean = {"node_id": node_id, "timestamp_ms": timestamp, "clock_synchronized": payload.get("clock_synchronized") is True,
             "pressure_adc_raw": adc, "flow_hz": hz, "temperature_c": temp,
             "temperature_age_ms": temp_age, "temperature_sensor_connected": temp_connected}
    return node_id, clean


def _calibrated_reading(node: dict, cal: dict) -> dict:
    entry = cal.get("nodes", {}).get(node["node_id"], {})
    ppoints = entry.get("pressure_points", [])
    qpoints = entry.get("flow_points", [])
    pressure, pressure_error = None, None
    flow, flow_error = None, None
    if len(ppoints) < 2:
        pressure_error = "at least two pressure calibration points are required"
    else:
        try:
            pressure = calibration.apply_linear(ppoints, "adc_raw", "pressure_pa", node["pressure_adc_raw"])
            if pressure < 0:
                raise ValueError("calibrated pressure is negative; check zero and calibration points")
        except (ValueError, TypeError, KeyError) as exc:
            pressure, pressure_error = None, str(exc)
    if len(qpoints) < 2:
        flow_error = "at least two flow calibration points are required"
    else:
        try:
            flow = calibration.apply_linear(qpoints, "hz", "flow_m3_s", node["flow_hz"])
            if flow < 0:
                raise ValueError("calibrated flow is negative; check the flow calibration")
        except (ValueError, TypeError, KeyError) as exc:
            flow, flow_error = None, str(exc)
    return {"node_id": node["node_id"], "timestamp_ms": node["timestamp_ms"], "clock_synchronized": node["clock_synchronized"],
            "pressure_adc_raw": node["pressure_adc_raw"], "flow_hz": node["flow_hz"], "P": pressure, "Q": flow,
            "pressure_error": pressure_error, "flow_error": flow_error,
            "T": node["temperature_c"], "temperature_age_ms": node.get("temperature_age_ms"),
            "temperature_sensor_connected": node.get("temperature_sensor_connected"),
            "received_monotonic": node["received_monotonic"], "received_at": node["received_at"]}


def _add_temperature_status(output: dict, inlet: dict | None, now_mono: float) -> None:
    """Expose last valid inlet temperature while marking stale/disconnected data explicitly."""
    value = inlet.get("T") if inlet else None
    base_age = inlet.get("temperature_age_ms") if inlet else None
    received = inlet.get("received_monotonic") if inlet else None
    age = (base_age + max(0, int((now_mono - received) * 1000))) if base_age is not None and received is not None else None
    connected = inlet.get("temperature_sensor_connected") if inlet else None
    if connected is False:
        status = "DISCONNECTED"
    elif value is None:
        status = "UNAVAILABLE"
    elif age is not None and age > TEMPERATURE_STALE_AFTER_MS:
        status = "STALE"
    elif age is None or connected is not True:
        status = "UNVERIFIED"
    else:
        status = "LIVE"
    output["temperature_value_c"] = value
    output["temperature_age_ms"] = age
    output["temperature_status"] = status
    output["T"] = value if status == "LIVE" else None


def _retain_last_temperature(previous: dict | None, current: dict, received_monotonic: float) -> None:
    """Carry the last valid sample through transient null payloads without resetting its age."""
    if previous is None or current.get("temperature_c") is not None or previous.get("temperature_c") is None:
        return
    previous_age = previous.get("temperature_age_ms")
    previous_received = previous.get("received_monotonic")
    if previous_age is not None and previous_received is not None:
        current["temperature_age_ms"] = previous_age + max(0, int((received_monotonic - previous_received) * 1000))
    current["temperature_c"] = previous["temperature_c"]
    if current.get("temperature_sensor_connected") is None:
        current["temperature_sensor_connected"] = previous.get("temperature_sensor_connected")


def _evaluate(now_ms: int | None = None) -> dict:
    global _latest, _last_pair, _leak_streak
    calibration_error = None
    try:
        cal = _load_calibration()
    except (ValueError, OSError, TypeError) as exc:
        cal = {}
        calibration_error = str(exc)
    now_mono = time.monotonic()
    nodes = {name: _calibrated_reading(node, cal) for name, node in _nodes.items()}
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
    "hydraulic_leak_detected": None,
    "hydraulic_leak_status": "NOT_EVALUATED",
    "x_est": None,
    "uncertainty_lower": None,
    "uncertainty_upper": None,
    "residual": None,
    "confidence": None,
    "hydraulic": {},
    "analysis_status": "invalid_calibration_file" if calibration_error else "waiting_for_nodes",
    "analysis_reason": calibration_error,
    "calibration_errors": {},
    "flow_ratio": None,
    "flow_ratio_status": "Waiting for a fresh synchronized flow pair",
    "paired_raw_pressure_inlet_adc": None,
    "paired_raw_pressure_outlet_adc": None,
    "raw_pressure_difference_adc": None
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
            if node.get("pressure_error"):
                output["calibration_errors"][f"pressure_{name}"] = node["pressure_error"]
            if node.get("flow_error"):
                output["calibration_errors"][f"flow_{name}"] = node["flow_error"]

    _add_temperature_status(output, nodes.get("inlet"), now_mono)

    if not all(output["node_status"][n]["connected"] for n in ("inlet", "outlet")):
        _leak_streak = 0
        output["analysis_status"] = "stale_or_disconnected_node"
        output["leak_status"] = "SENSOR_DISCONNECTED"
        missing = [name for name in ("inlet", "outlet") if not output["node_status"][name]["connected"]]
        output["analysis_reason"] = "Fresh paired flow readings require both nodes; stale or missing: " + ", ".join(missing)
        _mark_flow_unavailable(output)
        _latest = output
        return output
    inlet, outlet = nodes["inlet"], nodes["outlet"]
    if not inlet["clock_synchronized"] or not outlet["clock_synchronized"] or inlet["timestamp_ms"] is None or outlet["timestamp_ms"] is None:
        _leak_streak = 0
        output["analysis_status"] = "missing_or_unsynchronized_timestamps"
        output["leak_status"] = "WAITING_FOR_SYNCHRONIZED_DATA"
        output["analysis_reason"] = "Waiting for both nodes to report synchronized timestamps."
        _mark_flow_unavailable(output)
        _latest = output
        return output
    skew = abs(inlet["timestamp_ms"] - outlet["timestamp_ms"])
    output["timestamp_skew_ms"] = skew
    sample_age = int(time.time() * 1000) - max(inlet["timestamp_ms"], outlet["timestamp_ms"])
    if sample_age > STALE_AFTER_MS or sample_age < -STALE_AFTER_MS:
        _leak_streak = 0
        output["analysis_status"] = "stale_or_future_sample"
        output["leak_status"] = "STALE_SENSOR_DATA"
        output["analysis_reason"] = "The paired sensor timestamp is outside the accepted freshness window."
        _mark_flow_unavailable(output)
        _latest = output
        return output
    if skew > MAX_PAIR_SKEW_MS:
        _leak_streak = 0
        output["analysis_status"] = "timestamp_skew_exceeded"
        output["leak_status"] = "WAITING_FOR_SYNCHRONIZED_DATA"
        output["analysis_reason"] = f"Node timestamp skew ({skew} ms) exceeds the {MAX_PAIR_SKEW_MS} ms pairing limit."
        _mark_flow_unavailable(output)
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
        for key in ("raw_pressure_inlet", "raw_pressure_outlet", "raw_flow_inlet_hz", "raw_flow_outlet_hz"):
            previous[key] = output[key]
        _add_temperature_status(previous, nodes.get("inlet"), now_mono)
        previous["pair_status"] = "current_pair" if pair == _last_pair else "waiting_for_both_nodes_to_advance"
        _latest = previous
        return previous
    _last_pair = pair
    output.update({"P1": inlet["P"], "P2": outlet["P"], "Q1": inlet["Q"], "Q2": outlet["Q"]})
    output["timestamp_ms"] = max(inlet["timestamp_ms"], outlet["timestamp_ms"])
    output["paired_raw_pressure_inlet_adc"] = inlet["pressure_adc_raw"]
    output["paired_raw_pressure_outlet_adc"] = outlet["pressure_adc_raw"]
    output["raw_pressure_difference_adc"] = inlet["pressure_adc_raw"] - outlet["pressure_adc_raw"]
    output["flow_frequency_inlet_hz"] = inlet["flow_hz"]
    output["flow_frequency_outlet_hz"] = outlet["flow_hz"]
    if outlet["flow_hz"] > 0:
        output["flow_ratio"] = inlet["flow_hz"] / outlet["flow_hz"]
        output["flow_ratio_status"] = "Q1 / Q2"
    else:
        output["flow_ratio"] = None
        output["flow_ratio_status"] = "Undefined because outlet flow frequency is zero"
    if output["Q1"] is not None and output["Q2"] is not None:
        output["Q_leak"] = output["Q1"] - output["Q2"]
    flow_config = dict(cal.get("flow_state", {}))
    flow_config["pipe_length_m"] = cal.get("system", {}).get("pipe_length_m")
    flow_result = _flow_state_machine.observe(
        inlet["flow_hz"], outlet["flow_hz"], output["timestamp_ms"],
        pressure_inlet_pa=inlet["P"], pressure_outlet_pa=outlet["P"],
        config=flow_config,
    )
    _apply_flow_state(output, flow_result)
    output["pressure_difference_pa"] = inlet["P"] - outlet["P"] if inlet["P"] is not None and outlet["P"] is not None else None
    output["temperature_c"] = inlet["T"]
    if any(output[key] is None for key in ("P1", "P2", "Q1", "Q2", "T")):
        _leak_streak = 0
        reasons = []
        for field, node, label in (("P1", inlet, "inlet pressure"), ("P2", outlet, "outlet pressure"),
                                   ("Q1", inlet, "inlet flow"), ("Q2", outlet, "outlet flow")):
            if output[field] is None:
                error = node.get("pressure_error" if field.startswith("P") else "flow_error")
                reasons.append(f"{label}: {error or 'calibration unavailable'}")
        if output["T"] is None:
            reasons.append(f"temperature: {output.get('temperature_status', 'unavailable').lower()}")
        if calibration_error:
            reasons.insert(0, f"calibration file: {calibration_error}")
        output["hydraulic_metrics_reason"] = "; ".join(reasons)
        output["analysis_status"] = "invalid_calibration_file" if calibration_error else "uncalibrated_or_temperature_unavailable"
        output["analysis_reason"] = output["hydraulic_metrics_reason"]
        _apply_flow_state(output, flow_result, persist_events=False)
        _latest = output
        return output
    output["timestamp_ms"] = max(inlet["timestamp_ms"], outlet["timestamp_ms"])
    config = cal.get("system", {})
    solution = leak_solver.solve_location(output, config)
    output["analysis_status"] = solution["status"]
    output["analysis_reason"] = solution.get("reason")
    if solution["status"] != "estimated_unvalidated":
        output["hydraulic_metrics_reason"] = solution.get("reason") or "Configure calibrated hydraulic inputs and pipe parameters."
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
        _leak_streak = 0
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
    output["hydraulic_leak_detected"] = output.get("leak_detected")
    output["hydraulic_leak_status"] = output.get("leak_status")
    _apply_flow_state(output, flow_result, persist_events=False)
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
        received_monotonic = time.monotonic()
        clean["received_monotonic"] = received_monotonic
        clean["received_at"] = storage.iso_utc()
        storage.append_jsonl(RAW_PATH, {k: v for k, v in clean.items() if k != "received_monotonic"})
        with _lock:
            _retain_last_temperature(_nodes.get(name), clean, received_monotonic)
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
