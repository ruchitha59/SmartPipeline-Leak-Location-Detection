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


if __name__ == "__main__":
    unittest.main()
