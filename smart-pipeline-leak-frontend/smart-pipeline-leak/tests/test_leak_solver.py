import unittest

from backend.hydraulic_model import predicted_head_drop, water_properties
from backend.leak_solver import solve_location


class LeakSolverTests(unittest.TestCase):
    def setUp(self):
        self.config = {"pipe_length_m": 1.0, "pipe_diameter_m": 0.02, "roughness_m": 1e-6,
                      "minor_loss_m": 0.01, "elevation_difference_m": 0.02, "sigma_head_m": 0.0005,
                      "grid_step_m": 0.001}
        self.q1, self.q2, self.t, self.x = 8.333333333e-5, 6.666666667e-5, 20.0, 0.63
        rho, mu = water_properties(self.t)
        pred = predicted_head_drop(self.x, 1.0, 0.02, self.q1, self.q2, rho, mu, 1e-6, 0.01, 0.02)
        # Invert the model's pressure/velocity-head difference to create a
        # deterministic unit-test measurement, not a hardware/demo data source.
        from backend.hydraulic_model import G, velocity
        kinetic_diff = (velocity(self.q1, 0.02)**2 - velocity(self.q2, 0.02)**2) / (2 * G)
        p1 = 250000.0
        p2 = p1 + rho * G * (kinetic_diff - pred["head_drop_m"])
        self.measurement = {"P1": p1, "P2": p2, "Q1": self.q1, "Q2": self.q2, "T": self.t}

    def test_recovers_synthetic_model_location_without_accuracy_claim(self):
        result = solve_location(self.measurement, self.config)
        self.assertEqual(result["status"], "estimated_unvalidated")
        self.assertAlmostEqual(result["x_est"], self.x, delta=0.001)
        self.assertLessEqual(result["uncertainty_lower"], self.x)
        self.assertGreaterEqual(result["uncertainty_upper"], self.x)

    def test_missing_sigma_blocks_location(self):
        config = dict(self.config); config["sigma_head_m"] = None
        result = solve_location(self.measurement, config)
        self.assertEqual(result["status"], "uncalibrated")

    def test_missing_temperature_blocks_location(self):
        measurement = dict(self.measurement); measurement["T"] = None
        self.assertEqual(solve_location(measurement, self.config)["status"], "unavailable")

    def test_invalid_temperature_is_reported(self):
        measurement = dict(self.measurement); measurement["T"] = 150
        self.assertEqual(solve_location(measurement, self.config)["status"], "invalid_model_input")


if __name__ == "__main__":
    unittest.main()
