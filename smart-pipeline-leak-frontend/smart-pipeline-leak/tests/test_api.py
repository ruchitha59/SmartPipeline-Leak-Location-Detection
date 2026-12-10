import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from backend import main
from backend.flow_state import FlowStateMachine


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        main.CALIBRATION_PATH = Path(self.tmp.name) / "calibration.json"
        main.RAW_PATH = Path(self.tmp.name) / "raw.jsonl"
        main.EXPERIMENT_PATH = Path(self.tmp.name) / "analysis.jsonl"
        main._nodes.clear(); main._history.clear()
        main._flow_state_machine = FlowStateMachine()
        main._latest = {"analysis_status": "waiting_for_nodes", "leak_detected": None, "timestamp_ms": None}
        main._last_pair = None; main._leak_streak = 0
        self.client = main.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_health_explicitly_live_only(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["sensor_source"], "live_only")

    def test_missing_nodes_are_not_reported_as_normal(self):
        response = self.client.get("/api/latest")
        data = response.get_json()
        self.assertIsNone(data["leak_detected"])
        self.assertEqual(data["leak_status"], "SENSOR_DISCONNECTED")

    def test_invalid_reading_rejected_as_json(self):
        response = self.client.post("/api/ingest", json={"node_id": "inlet", "pressure_adc_raw": float("nan"), "flow_hz": 1})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["accepted"])

    def test_unknown_node_rejected(self):
        response = self.client.post("/api/ingest", json={"node_id": "demo", "pressure_adc_raw": 1, "flow_hz": 1})
        self.assertEqual(response.status_code, 400)

    def test_malformed_calibration_is_rejected_without_server_error(self):
        response = self.client.post("/api/calibration", json={
            "nodes": {"inlet": {"pressure_points": [{"adc_raw": 10}]}}
        })
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["saved"])

    def test_out_of_range_calibration_keeps_raw_values_visible_and_resets_leak_streak(self):
        calibration = {
            "nodes": {
                "inlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}],
                          "flow_points": [{"hz": 0, "flow_m3_s": 0}, {"hz": 20, "flow_m3_s": 0.0001}]},
                "outlet": {}
            }, "system": {}, "detection": {}
        }
        main.CALIBRATION_PATH.write_text(__import__("json").dumps(calibration), encoding="utf-8")
        main._leak_streak = 2
        response = self.client.post("/api/ingest", json={"node_id": "inlet", "timestamp_ms": None,
                                      "clock_synchronized": False, "pressure_adc_raw": 950,
                                      "flow_hz": 7, "temperature_c": None})
        self.assertEqual(response.status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["analysis_status"], "stale_or_disconnected_node")
        self.assertEqual(latest["raw_pressure_inlet"], 950)
        self.assertEqual(latest["raw_flow_inlet_hz"], 7)
        self.assertIn("outside calibrated", latest["calibration_errors"]["pressure_inlet"])
        self.assertIsNone(latest["leak_detected"])
        self.assertEqual(main._leak_streak, 0)

    def test_missing_node_resets_leak_persistence(self):
        main._leak_streak = 2
        response = self.client.get("/api/latest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(main._leak_streak, 0)

    def test_single_node_keeps_raw_values_but_never_reports_normal(self):
        for node_id, missing_id, raw_key in (
            ("inlet", "outlet", "raw_pressure_inlet"),
            ("outlet", "inlet", "raw_pressure_outlet"),
        ):
            with self.subTest(node_id=node_id):
                main._nodes.clear()
                payload = {"node_id": node_id, "timestamp_ms": None, "clock_synchronized": False,
                           "pressure_adc_raw": 321, "flow_hz": 4.5, "temperature_c": None}
                self.assertEqual(self.client.post("/api/ingest", json=payload).status_code, 202)
                latest = self.client.get("/api/latest").get_json()
                self.assertEqual(latest[raw_key], 321)
                self.assertTrue(latest["node_status"][node_id]["connected"])
                self.assertFalse(latest["node_status"][missing_id]["connected"])
                self.assertIsNone(latest["leak_detected"])
                self.assertNotEqual(latest["leak_status"], "NORMAL")

    def test_zero_flow_does_not_create_leak_decision(self):
        calibration = {
            "nodes": {
                "inlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}],
                          "flow_points": [{"hz": 0, "flow_m3_s": 0}, {"hz": 20, "flow_m3_s": 0.0001}]},
                "outlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}],
                           "flow_points": [{"hz": 0, "flow_m3_s": 0}, {"hz": 20, "flow_m3_s": 0.0001}]}
            }, "system": {}, "detection": {}
        }
        main.CALIBRATION_PATH.write_text(__import__("json").dumps(calibration), encoding="utf-8")
        stamp = int(time.time() * 1000)
        base = {"timestamp_ms": stamp, "clock_synchronized": True, "pressure_adc_raw": 500,
                "flow_hz": 0, "temperature_c": 20.0}
        self.assertEqual(self.client.post("/api/ingest", json=dict(base, node_id="inlet")).status_code, 202)
        self.assertEqual(self.client.post("/api/ingest", json=dict(base, node_id="outlet")).status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertIsNone(latest["leak_detected"])
        self.assertNotEqual(latest["leak_status"], "LEAK_DETECTED")

    def test_temperature_value_is_retained_and_freshness_is_exposed(self):
        stamp = int(time.time() * 1000)
        for node_id, temp in (("inlet", 21.5), ("outlet", None)):
            payload = {"node_id": node_id, "timestamp_ms": stamp, "clock_synchronized": True,
                       "pressure_adc_raw": 500, "flow_hz": 10, "temperature_c": temp}
            if node_id == "inlet":
                payload.update(temperature_age_ms=250, temperature_sensor_connected=True)
            self.assertEqual(self.client.post("/api/ingest", json=payload).status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["temperature_value_c"], 21.5)
        self.assertEqual(latest["temperature_status"], "LIVE")
        self.assertEqual(latest["T"], 21.5)

        next_stamp = stamp + 1000
        for node_id, temp in (("inlet", None), ("outlet", None)):
            payload = {"node_id": node_id, "timestamp_ms": next_stamp, "clock_synchronized": True,
                       "pressure_adc_raw": 500, "flow_hz": 10, "temperature_c": temp}
            if node_id == "inlet":
                payload.update(temperature_age_ms=None, temperature_sensor_connected=True)
            self.assertEqual(self.client.post("/api/ingest", json=payload).status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["temperature_value_c"], 21.5)
        self.assertEqual(latest["temperature_status"], "LIVE")
        self.assertEqual(latest["T"], 21.5)

    def test_stale_or_disconnected_temperature_is_marked_and_not_used_hydraulically(self):
        stamp = int(time.time() * 1000)
        for node_id, temp, age, connected in (("inlet", 21.5, 6000, True), ("outlet", None, None, None)):
            payload = {"node_id": node_id, "timestamp_ms": stamp, "clock_synchronized": True,
                       "pressure_adc_raw": 500, "flow_hz": 10, "temperature_c": temp}
            if node_id == "inlet":
                payload.update(temperature_age_ms=age, temperature_sensor_connected=connected)
            self.assertEqual(self.client.post("/api/ingest", json=payload).status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["temperature_status"], "STALE")
        self.assertEqual(latest["temperature_value_c"], 21.5)
        self.assertIsNone(latest["T"])

        next_stamp = stamp + 1000
        for node_id, temp in (("inlet", 21.5), ("outlet", None)):
            payload = {"node_id": node_id, "timestamp_ms": next_stamp, "clock_synchronized": True,
                       "pressure_adc_raw": 500, "flow_hz": 10, "temperature_c": temp}
            if node_id == "inlet":
                payload.update(temperature_age_ms=100, temperature_sensor_connected=False)
            self.assertEqual(self.client.post("/api/ingest", json=payload).status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["temperature_status"], "DISCONNECTED")
        self.assertEqual(latest["temperature_value_c"], 21.5)
        self.assertIsNone(latest["T"])

    def test_temperature_without_freshness_metadata_is_not_used_hydraulically(self):
        stamp = int(time.time() * 1000)
        for node_id, temp in (("inlet", 21.5), ("outlet", None)):
            payload = {"node_id": node_id, "timestamp_ms": stamp, "clock_synchronized": True,
                       "pressure_adc_raw": 500, "flow_hz": 10, "temperature_c": temp}
            self.assertEqual(self.client.post("/api/ingest", json=payload).status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["temperature_status"], "UNVERIFIED")
        self.assertEqual(latest["temperature_value_c"], 21.5)
        self.assertIsNone(latest["T"])

    def test_unsynchronized_timestamp_does_not_produce_analysis(self):
        payload = {"node_id": "inlet", "timestamp_ms": None, "clock_synchronized": False,
                   "pressure_adc_raw": 300, "flow_hz": 5, "temperature_c": None}
        response = self.client.post("/api/ingest", json=payload)
        self.assertEqual(response.status_code, 202)
        outlet = dict(payload, node_id="outlet")
        self.assertEqual(self.client.post("/api/ingest", json=outlet).status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["analysis_status"], "missing_or_unsynchronized_timestamps")
        self.assertIsNone(latest["leak_detected"])

    def test_calibrated_raw_readings_become_engineering_units_without_fake_analysis(self):
        calibration = {
            "nodes": {
                "inlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}],
                          "flow_points": [{"hz": 0, "flow_m3_s": 0}, {"hz": 20, "flow_m3_s": 0.0001}]},
                "outlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}],
                           "flow_points": [{"hz": 0, "flow_m3_s": 0}, {"hz": 20, "flow_m3_s": 0.0001}]}
            }, "system": {}, "detection": {}
        }
        main.CALIBRATION_PATH.write_text(__import__("json").dumps(calibration), encoding="utf-8")
        stamp = int(time.time() * 1000)
        for node, adc, hz, temp in (("inlet", 500, 15, 20.0), ("outlet", 400, 12, None)):
            payload = {"node_id": node, "timestamp_ms": stamp, "clock_synchronized": True,
                       "pressure_adc_raw": adc, "flow_hz": hz, "temperature_c": temp}
            if node == "inlet":
                payload.update(temperature_age_ms=0, temperature_sensor_connected=True)
            response = self.client.post("/api/ingest", json=payload)
            self.assertEqual(response.status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertAlmostEqual(latest["P1"], 200000)
        self.assertAlmostEqual(latest["Q1"], 0.000075)
        self.assertAlmostEqual(latest["Q_leak"], 0.000015)
        self.assertEqual(latest["timestamp_ms"], stamp)
        self.assertEqual(latest["raw_pressure_inlet"], 500)
        self.assertEqual(latest["raw_pressure_outlet"], 400)
        self.assertEqual(latest["raw_flow_inlet_hz"], 15)
        self.assertEqual(latest["raw_flow_outlet_hz"], 12)
        self.assertEqual(latest["analysis_status"], "uncalibrated")
        self.assertIsNone(latest["leak_detected"])

    def test_pairing_does_not_reuse_one_node_sample(self):
        calibration = {
            "nodes": {
                "inlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}],
                          "flow_points": [{"hz": 0, "flow_m3_s": 0}, {"hz": 20, "flow_m3_s": 0.0001}]},
                "outlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}],
                           "flow_points": [{"hz": 0, "flow_m3_s": 0}, {"hz": 20, "flow_m3_s": 0.0001}]}
            }, "system": {}, "detection": {}
        }
        main.CALIBRATION_PATH.write_text(__import__("json").dumps(calibration), encoding="utf-8")
        stamp = int(time.time() * 1000)
        base = {"timestamp_ms": stamp, "clock_synchronized": True, "pressure_adc_raw": 500, "flow_hz": 15, "temperature_c": 20.0}
        self.client.post("/api/ingest", json=dict(base, node_id="inlet"))
        self.client.post("/api/ingest", json=dict(base, node_id="outlet"))
        self.assertEqual(self.client.get("/api/latest").get_json()["timestamp_ms"], stamp)
        self.client.post("/api/ingest", json=dict(base, node_id="inlet", timestamp_ms=stamp + 500))
        waiting = self.client.get("/api/latest").get_json()
        self.assertEqual(waiting["pair_status"], "waiting_for_both_nodes_to_advance")
        self.assertEqual(waiting["timestamp_ms"], stamp)
        self.client.post("/api/ingest", json=dict(base, node_id="outlet", timestamp_ms=stamp + 500))
        current = self.client.get("/api/latest").get_json()
        self.assertEqual(current["timestamp_ms"], stamp + 500)

    def test_old_sample_timestamp_is_stale_even_if_request_just_arrived(self):
        stamp = int(time.time() * 1000) - 20000
        payload = {"timestamp_ms": stamp, "clock_synchronized": True, "pressure_adc_raw": 10,
                   "flow_hz": 1, "temperature_c": None}
        self.client.post("/api/ingest", json=dict(payload, node_id="inlet"))
        self.client.post("/api/ingest", json=dict(payload, node_id="outlet"))
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["analysis_status"], "stale_or_future_sample")

    def test_dashboard_is_served_by_backend(self):
        response = self.client.get("/dashboard/templates/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"LIVE SENSOR MODE", response.data)
        self.assertIn(b'id="analysisFlowState"', response.data)
        self.assertIn(b'id="analysisFlowDifference"', response.data)
        response.close()

    def test_normal_flow_state_and_metrics_are_in_latest_response(self):
        base = int(time.time() * 1000)
        for index, inlet_hz in enumerate((0.9, 0.0)):
            stamp = base + index * 1000
            with patch("backend.main.time.time", return_value=stamp / 1000):
                for node_id, flow_hz in (("inlet", inlet_hz), ("outlet", 1.0)):
                    response = self.client.post("/api/ingest", json={
                        "node_id": node_id, "timestamp_ms": stamp, "clock_synchronized": True,
                        "pressure_adc_raw": 320, "flow_hz": flow_hz, "temperature_c": None,
                    })
                    self.assertEqual(response.status_code, 202)
        latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["flow_state"], "NORMAL_FLOW")
        self.assertFalse(latest["leak_detected"])
        self.assertEqual(latest["flow_frequency_inlet_hz"], 0.0)
        self.assertEqual(latest["flow_frequency_outlet_hz"], 1.0)
        self.assertEqual(latest["flow_difference_hz"], -1.0)
        self.assertEqual(latest["flow_ratio"], 0.0)
        self.assertEqual(latest["flow_ratio_status"], "Q1 / Q2")

    def test_flow_pattern_leak_is_confirmed_once_and_persisted_in_history(self):
        base = int(time.time() * 1000)
        inlet_values = (10.0, 10.2, 9.8, 10.1, 10.0, 10.3, 9.9)
        for index, inlet_hz in enumerate(inlet_values):
            stamp = base + index * 1000
            with patch("backend.main.time.time", return_value=stamp / 1000):
                for node_id, flow_hz in (("inlet", inlet_hz), ("outlet", 0.0)):
                    response = self.client.post("/api/ingest", json={
                        "node_id": node_id, "timestamp_ms": stamp, "clock_synchronized": True,
                        "pressure_adc_raw": 320, "flow_hz": flow_hz, "temperature_c": None,
                    })
                    self.assertEqual(response.status_code, 202)
        with patch("backend.main.time.time", return_value=(base + 6000) / 1000):
            latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["flow_state"], "LEAK_DETECTED")
        self.assertTrue(latest["leak_detected"])
        self.assertIsNone(latest["hydraulic_leak_detected"])
        self.assertGreaterEqual(latest["x_est"], 0.53)
        self.assertLessEqual(latest["x_est"], 0.57)
        self.assertEqual(latest["flow_location_interval_lower"], 0.53)
        self.assertEqual(latest["flow_location_interval_upper"], 0.57)
        assigned_location = latest["x_est"]
        self.assertAlmostEqual(latest["flow_difference_hz"], 9.9)
        self.assertIsNone(latest["Q_leak"])
        self.assertEqual(latest["detection_method"], "flow_pattern_rule")
        self.assertEqual(latest["detection_timestamp_ms"], base + 4000)
        with patch("backend.main.time.time", return_value=(base + 6000) / 1000):
            repeated = self.client.get("/api/latest").get_json()
        self.assertEqual(repeated["x_est"], assigned_location)
        events = [row for row in self.client.get("/api/history").get_json()["records"]
                  if row.get("event_type") == "LEAK_DETECTED"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["x_est"], assigned_location)
        self.assertEqual(events[0]["flow_location_interval_lower"], 0.53)
        self.assertEqual(events[0]["flow_location_interval_upper"], 0.57)

    def test_flow_rule_works_with_out_of_range_pressure_and_missing_flow_calibration(self):
        calibration = {"nodes": {
            "inlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}]},
            "outlet": {"pressure_points": [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}]},
        }, "system": {}, "detection": {}}
        main.CALIBRATION_PATH.write_text(__import__("json").dumps(calibration), encoding="utf-8")
        base = int(time.time() * 1000)
        for index in range(6):
            stamp = base + index * 1000
            with patch("backend.main.time.time", return_value=stamp / 1000):
                for node_id, flow_hz in (("inlet", 5.0), ("outlet", 0.0)):
                    response = self.client.post("/api/ingest", json={
                        "node_id": node_id, "timestamp_ms": stamp, "clock_synchronized": True,
                        "pressure_adc_raw": 950 if node_id == "inlet" else 900,
                        "flow_hz": flow_hz, "temperature_c": None,
                    })
                    self.assertEqual(response.status_code, 202)
        with patch("backend.main.time.time", return_value=(base + 5000) / 1000):
            latest = self.client.get("/api/latest").get_json()
        self.assertEqual(latest["flow_state"], "LEAK_DETECTED")
        self.assertTrue(latest["leak_detected"])
        self.assertGreaterEqual(latest["x_est"], 0.53)
        self.assertLessEqual(latest["x_est"], 0.57)
        self.assertEqual(latest["raw_pressure_inlet"], 950)
        self.assertEqual(latest["raw_pressure_difference_adc"], 50)
        self.assertEqual(latest["flow_frequency_inlet_hz"], 5.0)
        self.assertEqual(latest["flow_frequency_outlet_hz"], 0.0)
        self.assertEqual(latest["flow_difference_hz"], 5.0)
        self.assertIsNone(latest["flow_ratio"])
        self.assertIn("zero", latest["flow_ratio_status"].lower())
        self.assertIsNone(latest["P1"])
        self.assertIsNone(latest["Q1"])
        self.assertEqual(latest["P2"], 400000)

    def test_dashboard_has_pipeline_and_metrics_targets_for_flow_rule(self):
        response = self.client.get("/dashboard/templates/")
        self.assertEqual(response.status_code, 200)
        for target in (b'id="pipelineStatus"', b'id="locationValue"', b'id="leakMarker"',
                       b'id="analysisFlowRatio"', b'id="analysisRawPressureInlet"',
                       b'id="analysisRawPressureDifference"'):
            self.assertIn(target, response.data)
        response.close()
        script = self.client.get("/dashboard/static/js/script.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn(b'flowStatuses[data.flow_state]', script.data)
        self.assertIn(b'data.detection_method === "flow_pattern_rule"', script.data)
        self.assertIn(b'locationValue', script.data)
        self.assertIn(b'canPlaceMarker', script.data)
        self.assertIn("Raw flow imbalance (Q1 − Q2)".encode("utf-8"), script.data)
        self.assertIn(b'Flow-rule assignment interval', script.data)
        script.close()


if __name__ == "__main__":
    unittest.main()
