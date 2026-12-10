import unittest

from backend.calibration import apply_linear, fit_line, validate_calibration


class CalibrationTests(unittest.TestCase):
    def test_linear_fit_and_interpolation(self):
        points = [{"adc_raw": 100, "pressure_pa": 0}, {"adc_raw": 900, "pressure_pa": 400000}, {"adc_raw": 500, "pressure_pa": 200000}]
        slope, intercept = fit_line(points, "adc_raw", "pressure_pa")
        self.assertAlmostEqual(slope, 500)
        self.assertAlmostEqual(intercept, -50000)
        self.assertAlmostEqual(apply_linear(points, "adc_raw", "pressure_pa", 300), 100000)

    def test_extrapolation_rejected(self):
        with self.assertRaisesRegex(ValueError, "outside calibrated"):
            apply_linear([{"hz": 1, "flow_m3_s": 0.1}, {"hz": 5, "flow_m3_s": 0.5}], "hz", "flow_m3_s", 8)

    def test_duplicate_input_points_rejected(self):
        with self.assertRaisesRegex(ValueError, "nonzero range"):
            fit_line([{"x": 2, "y": 1}, {"x": 2, "y": 3}], "x", "y")

    def test_invalid_detection_configuration_rejected(self):
        with self.assertRaisesRegex(ValueError, "positive integer"):
            validate_calibration({"detection": {"consecutive_windows": 0}})

    def test_missing_calibration_coordinate_is_reported_as_value_error(self):
        with self.assertRaisesRegex(ValueError, "numeric adc_raw and pressure_pa"):
            validate_calibration({"nodes": {"inlet": {"pressure_points": [
                {"adc_raw": 10, "pressure_pa": 0}, {"adc_raw": 20}
            ]}}})

    def test_idle_delay_cannot_be_configured_below_five_seconds(self):
        with self.assertRaisesRegex(ValueError, "idle_after_ms.*5000"):
            validate_calibration({"flow_state": {"idle_after_ms": 4000}})

    def test_flow_comparison_thresholds_are_validated(self):
        with self.assertRaisesRegex(ValueError, "leak_min_ratio.*>= 1"):
            validate_calibration({"flow_state": {"leak_min_ratio": 0.9}})
        with self.assertRaisesRegex(ValueError, "leak_min_difference_hz.*non-negative"):
            validate_calibration({"flow_state": {"leak_min_difference_hz": None}})
        with self.assertRaisesRegex(ValueError, "estimated_leak_location_variation_m.*non-negative"):
            validate_calibration({"flow_state": {"estimated_leak_location_variation_m": -0.01}})


if __name__ == "__main__":
    unittest.main()
