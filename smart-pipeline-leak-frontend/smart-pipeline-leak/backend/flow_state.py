"""Stateful flow-pattern classification, independent of hydraulic localization."""

from __future__ import annotations

import math
import random


DEFAULT_FLOW_STATE = {
    "zero_flow_hz_max": 0.0,
    "leak_min_difference_hz": 1.0,
    "leak_min_ratio": 1.2,
    "idle_after_ms": 5000,
    "leak_confirmation_ms": 3000,
    "leak_confirm_samples": 5,
    "normal_confirm_samples": 2,
    "clear_confirm_samples": 2,
    "estimated_leak_location_m": 0.55,
    "estimated_leak_location_variation_m": 0.02,
    "idle_pressure_max_pa": None,
}

FLOW_STATE_LABELS = {
    "CALCULATING": "Calculating pipeline condition...",
    "NORMAL_FLOW": "NORMAL FLOW",
    "NO_WATER_FLOW": "NO WATER FLOW / IDLE",
    "LEAK_DETECTED": "LEAK DETECTED",
    "SENSOR_DATA_UNAVAILABLE": "SENSOR / DATA UNAVAILABLE",
}


class FlowStateMachine:
    """Classify distinct synchronized flow pairs and emit transition events."""

    def __init__(self):
        self.state = "CALCULATING"
        self.last_timestamp_ms = None
        self.leak_candidate_since_ms = None
        self.leak_candidate_samples = 0
        self.both_zero_since_ms = None
        self.normal_samples = 0
        self.leak_latched = False
        self.detection_timestamp_ms = None
        self.assigned_location_m = None
        self.assigned_location_interval_m = None
        self.location_clamped_to_pipe = False

    def reset(self):
        self.__init__()

    def unavailable(self):
        """Break candidate streaks on invalid transport while preserving a confirmed leak latch."""
        self.leak_candidate_since_ms = None
        self.leak_candidate_samples = 0
        self.both_zero_since_ms = None
        self.normal_samples = 0
        self.state = "SENSOR_DATA_UNAVAILABLE"
        return self._result(None, None, None)

    def _event(self, event_type, timestamp_ms, inlet_hz, outlet_hz, location_m=None, location_interval=None):
        return {
            "record_type": "event",
            "event_type": event_type,
            "event_id": f"{event_type}:{timestamp_ms}",
            "timestamp_ms": timestamp_ms,
            "flow_state": self.state,
            "leak_status": self.state,
            "inlet_flow_hz": inlet_hz,
            "outlet_flow_hz": outlet_hz,
            "flow_difference_hz": inlet_hz - outlet_hz,
            "x_est": location_m,
            "flow_location_interval_lower": location_interval[0] if location_interval else None,
            "flow_location_interval_upper": location_interval[1] if location_interval else None,
            "location_clamped_to_pipe": self.location_clamped_to_pipe if location_m is not None else False,
            "source": "LIVE_SENSOR_DATA",
            "detection_method": "flow_pattern_rule",
        }

    def _result(self, inlet_hz, outlet_hz, event, config=None):
        result = {
            "flow_state": self.state,
            "flow_state_label": FLOW_STATE_LABELS[self.state],
            "flow_difference_hz": inlet_hz - outlet_hz if inlet_hz is not None and outlet_hz is not None else None,
            "detection_timestamp_ms": self.detection_timestamp_ms if self.leak_latched else None,
            "leak_detected": True if self.leak_latched and self.state == "LEAK_DETECTED" else
                             False if self.state in ("NORMAL_FLOW", "NO_WATER_FLOW") else None,
            "x_est": self.assigned_location_m if self.leak_latched and self.state == "LEAK_DETECTED" else None,
            "flow_location_interval_lower": self.assigned_location_interval_m[0]
                if self.leak_latched and self.state == "LEAK_DETECTED" else None,
            "flow_location_interval_upper": self.assigned_location_interval_m[1]
                if self.leak_latched and self.state == "LEAK_DETECTED" else None,
            "location_clamped_to_pipe": self.location_clamped_to_pipe
                if self.leak_latched and self.state == "LEAK_DETECTED" else False,
            "detection_method": "flow_pattern_rule" if self.leak_latched and self.state == "LEAK_DETECTED" else None,
            "event": event,
        }
        return result

    def _assign_location(self, settings):
        center = float(settings["estimated_leak_location_m"])
        variation = float(settings["estimated_leak_location_variation_m"])
        low = max(0.0, center - variation)
        high = center + variation
        pipe_length = settings.get("pipe_length_m")
        clamped = False
        if pipe_length is not None:
            pipe_length = max(0.0, float(pipe_length))
            high = min(high, pipe_length)
            if low > high:
                low = high = pipe_length
                clamped = True
        if clamped:
            low = high = pipe_length
        else:
            low = round(low, 3)
            high = min(round(high, 3), pipe_length) if pipe_length is not None else round(high, 3)
        first_tick = math.ceil(low * 100 - 1e-9)
        last_tick = math.floor(high * 100 + 1e-9)
        location = random.SystemRandom().randint(first_tick, last_tick) / 100.0 if first_tick <= last_tick else round((low + high) / 2.0, 3)
        self.assigned_location_m = location
        self.assigned_location_interval_m = (low, high)
        self.location_clamped_to_pipe = clamped

    def observe(self, inlet_hz, outlet_hz, timestamp_ms, *, pressure_inlet_pa=None,
                pressure_outlet_pa=None, config=None):
        settings = dict(DEFAULT_FLOW_STATE)
        if config:
            settings.update({key: value for key, value in config.items() if value is not None})
        if (isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, int) or timestamp_ms <= 0 or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or v < 0
                    for v in (inlet_hz, outlet_hz))):
            return self.unavailable()
        if self.last_timestamp_ms is not None and timestamp_ms <= self.last_timestamp_ms:
            return self._result(inlet_hz, outlet_hz, None, settings)
        self.last_timestamp_ms = timestamp_ms
        previously_normal = self.state == "NORMAL_FLOW"
        zero_max = float(settings["zero_flow_hz_max"])
        inlet, outlet = float(inlet_hz), float(outlet_hz)
        both_zero = inlet <= zero_max and outlet <= zero_max

        if both_zero:
            if self.both_zero_since_ms is None:
                self.both_zero_since_ms = timestamp_ms
        else:
            self.both_zero_since_ms = None

        idle = self.both_zero_since_ms is not None and timestamp_ms - self.both_zero_since_ms > int(settings["idle_after_ms"])
        pressure_limit = settings.get("idle_pressure_max_pa")
        if idle and pressure_limit is not None:
            idle = (pressure_inlet_pa is not None and pressure_outlet_pa is not None and
                    pressure_inlet_pa <= float(pressure_limit) and pressure_outlet_pa <= float(pressure_limit))
        if idle:
            event = None
            if self.leak_latched:
                location = self.assigned_location_m
                location_interval = self.assigned_location_interval_m
                self.leak_latched = False
                self.detection_timestamp_ms = None
                self.state = "NO_WATER_FLOW"
                event = self._event("LEAK_CLEARED", timestamp_ms, inlet, outlet, location, location_interval)
            elif self.state != "NO_WATER_FLOW":
                self.state = "NO_WATER_FLOW"
                event = self._event("WATER_FLOW_STOPPED", timestamp_ms, inlet, outlet)
            self._reset_candidates()
            return self._result(inlet, outlet, event, settings)

        # Short both-zero readings do not replace a previously established state.
        if both_zero:
            self._reset_leak_candidate()
            self.normal_samples = 0
            if self.leak_latched:
                location = self.assigned_location_m
                location_interval = self.assigned_location_interval_m
                self.leak_latched = False
                self.detection_timestamp_ms = None
                self.state = "CALCULATING"
                event = self._event("LEAK_CLEARED", timestamp_ms, inlet, outlet, location, location_interval)
                return self._result(inlet, outlet, event, settings)
            elif previously_normal:
                self.state = "NORMAL_FLOW"
            else:
                self.state = "CALCULATING"
            return self._result(inlet, outlet, None, settings)

        difference = inlet - outlet
        difference_threshold = float(settings["leak_min_difference_hz"])
        # A leak is considered only while outlet flow is at the configured zero level.
        leak_condition = (outlet <= zero_max and difference > 0 and
                          difference >= difference_threshold)

        if leak_condition:
            if self.leak_candidate_since_ms is None:
                self.leak_candidate_since_ms = timestamp_ms
                self.leak_candidate_samples = 0
            self.leak_candidate_samples += 1
            self.normal_samples = 0
            elapsed = timestamp_ms - self.leak_candidate_since_ms
            confirmed = (elapsed > int(settings["leak_confirmation_ms"]) and
                         self.leak_candidate_samples >= int(settings["leak_confirm_samples"]))
            if self.leak_latched:
                self.state = "LEAK_DETECTED"
                return self._result(inlet, outlet, None, settings)
            if confirmed:
                self._assign_location(settings)
                self.leak_latched = True
                self.detection_timestamp_ms = timestamp_ms
                self.state = "LEAK_DETECTED"
                event = self._event("LEAK_DETECTED", timestamp_ms, inlet, outlet, self.assigned_location_m,
                                    self.assigned_location_interval_m)
                return self._result(inlet, outlet, event, settings)
            self.state = "CALCULATING"
            return self._result(inlet, outlet, None, settings)

        self._reset_leak_candidate()
        self.normal_samples += 1
        event = None
        if self.leak_latched:
            # Readings that no longer satisfy the leak condition clear the active leak.
            location = self.assigned_location_m
            location_interval = self.assigned_location_interval_m
            self.leak_latched = False
            self.detection_timestamp_ms = None
            self.state = "NORMAL_FLOW"
            event = self._event("LEAK_CLEARED", timestamp_ms, inlet, outlet, location, location_interval)
            state_event = self._event("NORMAL_FLOW_STARTED", timestamp_ms, inlet, outlet)
            self.normal_samples = 0
            result = self._result(inlet, outlet, event, settings)
            result["events"] = [event, state_event]
            return result
        if self.normal_samples >= int(settings["normal_confirm_samples"]):
            if self.state != "NORMAL_FLOW":
                self.state = "NORMAL_FLOW"
                event = self._event("NORMAL_FLOW_STARTED", timestamp_ms, inlet, outlet)
        else:
            self.state = "NORMAL_FLOW" if previously_normal else "CALCULATING"
        return self._result(inlet, outlet, event, settings)

    def _reset_leak_candidate(self):
        self.leak_candidate_since_ms = None
        self.leak_candidate_samples = 0

    def _reset_candidates(self):
        self._reset_leak_candidate()
        self.normal_samples = 0
