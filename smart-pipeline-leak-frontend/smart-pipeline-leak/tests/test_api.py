import tempfile
import time
import unittest
from pathlib import Path

from backend import main


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        main.CALIBRATION_PATH = Path(self.tmp.name) / "calibration.json"
        main.RAW_PATH = Path(self.tmp.name) / "raw.jsonl"
        main.EXPERIMENT_PATH = Path(self.tmp.name) / "analysis.jsonl"
        main._nodes.clear(); main._history.clear()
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
            response = self.client.post("/api/ingest", json={"node_id": node, "timestamp_ms": stamp,
                                       "clock_synchronized": True, "pressure_adc_raw": adc,
                                       "flow_hz": hz, "temperature_c": temp})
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
        response.close()


if __name__ == "__main__":
    unittest.main()
