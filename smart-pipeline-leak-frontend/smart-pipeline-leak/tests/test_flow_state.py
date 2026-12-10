import unittest

from backend.flow_state import FlowStateMachine


class FlowStateTests(unittest.TestCase):
    def setUp(self):
        self.detector = FlowStateMachine()

    def observe(self, timestamp, inlet, outlet, **kwargs):
        return self.detector.observe(inlet, outlet, timestamp, **kwargs)

    def test_outlet_higher_than_inlet_confirms_normal_flow(self):
        self.observe(1000, 8.0, 10.0)
        result = self.observe(2000, 7.5, 10.5)
        self.assertEqual(result["flow_state"], "NORMAL_FLOW")
        self.assertFalse(result["leak_detected"])
        self.assertIsNone(result["x_est"])

    def test_zero_outlet_and_high_inlet_confirms_leak_once(self):
        for stamp in range(1000, 6000, 1000):
            result = self.observe(stamp, 10.0, 0.0)
            if stamp < 5000:
                self.assertNotEqual(result["flow_state"], "LEAK_DETECTED")
        self.assertEqual(result["flow_state"], "LEAK_DETECTED")
        self.assertTrue(result["leak_detected"])
        self.assertGreaterEqual(result["x_est"], 0.53)
        self.assertLessEqual(result["x_est"], 0.57)
        self.assertIn(result["x_est"], (0.53, 0.54, 0.55, 0.56, 0.57))
        self.assertEqual(result["event"]["event_type"], "LEAK_DETECTED")
        self.assertEqual(result["event"]["x_est"], result["x_est"])
        self.assertEqual(result["flow_location_interval_lower"], 0.53)
        self.assertEqual(result["flow_location_interval_upper"], 0.57)
        self.assertAlmostEqual((result["flow_location_interval_lower"] + result["flow_location_interval_upper"]) / 2, 0.55)
        self.assertEqual(result["event"]["flow_location_interval_lower"], 0.53)
        self.assertEqual(result["event"]["flow_location_interval_upper"], 0.57)
        self.assertEqual(result["event"]["timestamp_ms"], 5000)
        repeated = self.observe(7000, 10.0, 0.0)
        self.assertIsNone(repeated["event"])
        self.assertEqual(repeated["x_est"], result["x_est"])

    def test_assigned_location_and_interval_respect_configured_pipe_length(self):
        for stamp in range(1000, 7000, 1000):
            result = self.observe(stamp, 10.0, 0.0, config={"pipe_length_m": 0.56})
        self.assertEqual(result["flow_state"], "LEAK_DETECTED")
        self.assertGreaterEqual(result["x_est"], 0.53)
        self.assertLessEqual(result["x_est"], 0.56)
        self.assertEqual(result["flow_location_interval_upper"], 0.56)

    def test_small_flow_difference_is_treated_as_noise_and_resets_candidate(self):
        self.observe(1000, 10.0, 0.0)
        self.observe(2000, 10.0, 0.0)
        noise = self.observe(3000, 10.4, 10.0)
        self.assertNotEqual(noise["flow_state"], "LEAK_DETECTED")
        self.assertEqual(self.detector.leak_candidate_samples, 0)
        for stamp in range(4000, 7000, 1000):
            result = self.observe(stamp, 10.0, 0.0)
        self.assertNotEqual(result["flow_state"], "LEAK_DETECTED")

    def test_ratio_threshold_rejects_small_relative_difference(self):
        self.observe(1000, 11.0, 10.0)
        result = self.observe(2000, 11.0, 10.0)
        self.assertEqual(result["flow_state"], "NORMAL_FLOW")
        self.assertFalse(result["leak_detected"])

    def test_temporary_zero_readings_do_not_override_idle_or_confirm_leak(self):
        self.observe(1000, 10.0, 5.0)
        self.observe(2000, 0.0, 0.0)
        self.observe(3000, 10.0, 5.0)
        result = self.observe(4000, 10.0, 5.0)
        self.assertEqual(result["flow_state"], "NORMAL_FLOW")
        self.assertIsNot(result["leak_detected"], True)

    def test_single_outlet_zero_spike_is_not_a_confirmed_leak(self):
        self.observe(1000, 10.0, 0.0)
        recovered = self.observe(2000, 10.0, 10.0)
        self.assertEqual(recovered["flow_state"], "CALCULATING")
        self.assertIsNot(recovered["leak_detected"], True)
        self.assertEqual(self.detector.leak_candidate_samples, 0)

    def test_nonzero_outlet_never_confirms_leak_even_with_high_inlet(self):
        for stamp in range(1000, 10000, 1000):
            result = self.observe(stamp, 10.0, 5.0)
        self.assertNotEqual(result["flow_state"], "LEAK_DETECTED")
        self.assertFalse(result["leak_detected"])

    def test_confirmation_requires_more_than_three_seconds(self):
        settings = {"leak_confirm_samples": 2}
        self.observe(1000, 10.0, 0.0, config=settings)
        at_three_seconds = self.observe(4000, 10.0, 0.0, config=settings)
        self.assertNotEqual(at_three_seconds["flow_state"], "LEAK_DETECTED")
        after_three_seconds = self.observe(4001, 10.0, 0.0, config=settings)
        self.assertEqual(after_three_seconds["flow_state"], "LEAK_DETECTED")

    def test_both_zero_flow_remains_idle_and_suppresses_leak(self):
        self.observe(1000, 0.0, 0.0)
        at_five_seconds = self.observe(6000, 0.0, 0.0)
        self.assertNotEqual(at_five_seconds["flow_state"], "NO_WATER_FLOW")
        idle = self.observe(6001, 0.0, 0.0)
        self.assertEqual(idle["flow_state"], "NO_WATER_FLOW")
        self.assertFalse(idle["leak_detected"])
        self.assertIsNone(idle["x_est"])
        self.assertEqual(idle["event"]["event_type"], "WATER_FLOW_STOPPED")

    def test_idle_pressure_limit_is_applied_only_when_configured(self):
        config = {"idle_pressure_max_pa": 1000}
        self.observe(1000, 0, 0, pressure_inlet_pa=2000, pressure_outlet_pa=100, config=config)
        result = self.observe(7000, 0, 0, pressure_inlet_pa=2000, pressure_outlet_pa=100, config=config)
        self.assertNotEqual(result["flow_state"], "NO_WATER_FLOW")

    def test_nonzero_outlet_clears_confirmed_leak_immediately(self):
        for stamp in range(1000, 7000, 1000):
            leak = self.observe(stamp, 10, 0)
        self.assertEqual(leak["flow_state"], "LEAK_DETECTED")
        cleared = self.observe(7000, 8, 10)
        self.assertEqual(cleared["flow_state"], "NORMAL_FLOW")
        self.assertFalse(cleared["leak_detected"])
        self.assertEqual([event["event_type"] for event in cleared["events"]],
                         ["LEAK_CLEARED", "NORMAL_FLOW_STARTED"])
        self.assertIsNone(self.observe(8000, 8, 10)["event"])

    def test_duplicate_timestamp_does_not_advance_confirmation_or_duplicate_event(self):
        self.observe(1000, 10, 0)
        repeated = self.observe(1000, 10, 0)
        self.assertNotEqual(repeated["flow_state"], "LEAK_DETECTED")
        self.assertIsNone(repeated["event"])

    def test_sensor_unavailable_breaks_candidate_streak(self):
        self.observe(1000, 10, 0)
        self.observe(2000, 10, 0)
        unavailable = self.detector.unavailable()
        self.assertEqual(unavailable["flow_state"], "SENSOR_DATA_UNAVAILABLE")
        for timestamp in range(3000, 7000, 1000):
            result = self.observe(timestamp, 10, 0)
        self.assertNotEqual(result["flow_state"], "LEAK_DETECTED")

    def test_invalid_flow_marks_data_unavailable(self):
        result = self.observe(1000, -1.0, 0.0)
        self.assertEqual(result["flow_state"], "SENSOR_DATA_UNAVAILABLE")
        self.assertIsNone(result["leak_detected"])


if __name__ == "__main__":
    unittest.main()
