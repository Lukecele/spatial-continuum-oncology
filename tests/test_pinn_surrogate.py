"""Unit tests for the zero-dependency Physics-Informed Neural Surrogate & Inverse Parameter MLE."""

import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from spatial_continuum.pinn_surrogate import (
    SanctuaryPINNSurrogate,
    bessel_k0,
    exact_radial_drug_profile,
    infer_penetration_length_mle,
)


class TestSanctuaryPINNSurrogate(unittest.TestCase):
    def test_bessel_k0_matches_reference_values(self):
        # Abramowitz & Stegun table values: K0(1.0)=0.4210244, K0(2.0)=0.1138939, K0(5.0)=0.0036911
        self.assertAlmostEqual(bessel_k0(1.0), 0.4210244, places=5)
        self.assertAlmostEqual(bessel_k0(2.0), 0.1138939, places=5)
        self.assertAlmostEqual(bessel_k0(5.0), 0.0036911, places=5)

    def test_pinn_surrogate_converges_and_satisfies_boundary(self):
        model = SanctuaryPINNSurrogate(hidden_dim=12, seed=42)
        summary = model.fit(epochs=160, lr=0.035, seed=42)

        self.assertLess(summary.final_loss, summary.initial_loss * 0.25)
        self.assertEqual(summary.boundary_error, 0.0)
        self.assertLess(summary.val_mae, 0.035)
        self.assertLess(summary.mean_pde_residual, 1e-4)

        # Monotonic decay along radius
        c50 = model.predict(50.0, 624.0)
        c300 = model.predict(300.0, 624.0)
        c600 = model.predict(600.0, 624.0)
        self.assertGreater(c50, c300)
        self.assertGreater(c300, c600)

    def test_inverse_mle_recovers_diffusion_length_under_noise(self):
        rng = random.Random(77)
        true_lam = 624.0
        radii = [20.0, 50.0, 100.0, 180.0, 280.0, 400.0, 550.0, 700.0]
        obs = [
            max(0.005, exact_radial_drug_profile(r, true_lam) + rng.gauss(0.0, 0.01))
            for r in radii
        ]
        fit = infer_penetration_length_mle(radii, obs, lam_init=300.0)
        self.assertLess(abs(fit["lambda_mle_um"] - true_lam) / true_lam, 0.08)
        self.assertGreater(fit["se_um"], 0.0)
        self.assertLess(fit["rmse"], 0.025)


if __name__ == "__main__":
    unittest.main()
