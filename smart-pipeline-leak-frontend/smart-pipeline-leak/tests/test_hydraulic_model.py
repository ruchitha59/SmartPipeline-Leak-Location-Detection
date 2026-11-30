import math
import unittest

from backend.hydraulic_model import (
    friction_factor, pipe_area, predicted_head_drop, reynolds_number, velocity, water_properties,
)


class HydraulicModelTests(unittest.TestCase):
    def test_area_and_velocity(self):
        self.assertAlmostEqual(pipe_area(0.02), math.pi * 0.02**2 / 4)
        self.assertAlmostEqual(velocity(1e-4, 0.02), 1e-4 / pipe_area(0.02))

    def test_water_properties_are_physical_in_range(self):
        rho, mu = water_properties(20.0)
        self.assertGreater(rho, 990)
        self.assertLess(rho, 1000)
        self.assertGreater(mu, 0.0009)
        self.assertLess(mu, 0.0011)
        with self.assertRaises(ValueError):
            water_properties(101)

    def test_laminar_factor(self):
        self.assertEqual(friction_factor(1000, 1e-6, 0.02), 0.064)

    def test_turbulent_colebrook_solution_satisfies_equation(self):
        re, roughness, diameter = 10000.0, 1e-5, 0.02
        f = friction_factor(re, roughness, diameter)
        lhs = 1 / math.sqrt(f)
        rhs = -2 * math.log10(roughness / (3.7 * diameter) + 2.51 / (re * math.sqrt(f)))
        self.assertAlmostEqual(lhs, rhs, places=9)

    def test_transitional_regime_is_not_silently_approximated(self):
        with self.assertRaisesRegex(ValueError, "transitional"):
            friction_factor(3000, 1e-6, 0.02)

    def test_invalid_geometry_rejected(self):
        with self.assertRaises(ValueError):
            pipe_area(0)
        with self.assertRaises(ValueError):
            reynolds_number(1e-4, 0.02, 1000, 0)

    def test_candidate_head_drop_includes_elevation_once(self):
        result = predicted_head_drop(0.5, 1.0, 0.02, 8.333e-5, 6.667e-5, 998.2, 1.002e-3, 1e-6, 0.01, 0.03)
        self.assertGreater(result["head_drop_m"], 0.03)
        self.assertTrue(math.isfinite(result["head_drop_m"]))


if __name__ == "__main__":
    unittest.main()
