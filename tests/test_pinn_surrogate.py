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

    def test_analytical_pde_residual_matches_spatial_finite_difference(self):
        model = SanctuaryPINNSurrogate(hidden_dim=6, seed=123)
        for j in range(model.hidden_dim):
            model.b1[j] = 0.25 * (j - 2.5)
        model.b2 = -0.35

        h = 1e-4
        for r, lam in [(45.0, 320.0), (165.0, 624.0), (420.0, 780.0)]:
            c_m = model.predict(r - h, lam)
            c_0 = model.predict(r, lam)
            c_p = model.predict(r + h, lam)
            fd_res = ((c_p - 2.0 * c_0 + c_m) / (h * h)) + (((c_p - c_m) / (2.0 * h)) / r) - (c_0 / (lam * lam))
            an_res = model.pde_residual(r, lam)
            self.assertLess(abs(an_res - fd_res), 1e-7)

    def test_analytical_gradients_match_central_finite_differences(self):
        """Verify exact analytical gradients of L_total = L_data + lambda_pde * L_pde for every parameter."""
        model = SanctuaryPINNSurrogate(hidden_dim=5, seed=99)
        for j in range(model.hidden_dim):
            model.b1[j] = 0.2 * (j - 2.0)
        model.b2 = -0.3

        train_pts = [
            (25.0, 250.0, exact_radial_drug_profile(25.0, 250.0)),
            (120.0, 500.0, exact_radial_drug_profile(120.0, 500.0)),
            (360.0, 750.0, exact_radial_drug_profile(360.0, 750.0)),
        ]
        colloc_pts = [(50.0, 300.0), (165.0, 624.0), (350.0, 750.0)]
        eps = 1e-6

        def assert_grad_matches(tpts, cpts, pde_weight):
            _, _, _, g_w1, g_b1, g_w2, g_b2 = model.compute_loss_and_grads(
                tpts, cpts, pde_weight=pde_weight
            )
            max_abs_err = 0.0
            max_rel_err = 0.0

            # Check b2
            orig = model.b2
            model.b2 = orig + eps
            lp = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
            model.b2 = orig - eps
            lm = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
            model.b2 = orig
            fd = (lp - lm) / (2.0 * eps)
            err = abs(g_b2 - fd)
            max_abs_err = max(max_abs_err, err)
            max_rel_err = max(max_rel_err, err / max(abs(fd), abs(g_b2), 1e-12))

            for j in range(model.hidden_dim):
                # Check w2[j]
                orig = model.w2[j]
                model.w2[j] = orig + eps
                lp = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
                model.w2[j] = orig - eps
                lm = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
                model.w2[j] = orig
                fd = (lp - lm) / (2.0 * eps)
                err = abs(g_w2[j] - fd)
                max_abs_err = max(max_abs_err, err)
                max_rel_err = max(max_rel_err, err / max(abs(fd), abs(g_w2[j]), 1e-12))

                # Check b1[j]
                orig = model.b1[j]
                model.b1[j] = orig + eps
                lp = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
                model.b1[j] = orig - eps
                lm = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
                model.b1[j] = orig
                fd = (lp - lm) / (2.0 * eps)
                err = abs(g_b1[j] - fd)
                max_abs_err = max(max_abs_err, err)
                max_rel_err = max(max_rel_err, err / max(abs(fd), abs(g_b1[j]), 1e-12))

                # Check w1[j][0] and w1[j][1]
                for d in range(2):
                    orig = model.w1[j][d]
                    model.w1[j][d] = orig + eps
                    lp = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
                    model.w1[j][d] = orig - eps
                    lm = model.compute_loss_and_grads(tpts, cpts, pde_weight=pde_weight)[0]
                    model.w1[j][d] = orig
                    fd = (lp - lm) / (2.0 * eps)
                    err = abs(g_w1[j][d] - fd)
                    max_abs_err = max(max_abs_err, err)
                    max_rel_err = max(max_rel_err, err / max(abs(fd), abs(g_w1[j][d]), 1e-12))

            self.assertLess(max_abs_err, 1e-7)
            self.assertLess(max_rel_err, 1e-5)

        # 1. Pure physics PDE loss gradient check (no data term masking PDE gradients)
        assert_grad_matches([], colloc_pts, pde_weight=1.0)
        assert_grad_matches([], colloc_pts, pde_weight=1e6)
        # 2. Combined total loss L_data + lambda_pde * L_pde gradient check
        assert_grad_matches(train_pts, colloc_pts, pde_weight=0.5)
        assert_grad_matches(train_pts, colloc_pts, pde_weight=5e6)

    def test_physics_residual_regularization_reduces_pde_loss(self):
        """Training with lambda_pde > 0 must strictly reduce L_pde vs lambda_pde = 0."""
        val_colloc = [
            (r, lam)
            for lam in (275.0, 425.0, 580.0, 700.0)
            for r in (35.0, 90.0, 220.0, 400.0, 600.0)
        ]

        model_data_only = SanctuaryPINNSurrogate(hidden_dim=12, seed=42)
        summ_data_only = model_data_only.fit(epochs=140, lr=0.035, pde_weight=0.0, seed=42)
        pde_loss_data_only = sum(
            model_data_only.pde_residual(r, lam) ** 2 for r, lam in val_colloc
        ) / len(val_colloc)

        model_pinn = SanctuaryPINNSurrogate(hidden_dim=12, seed=42)
        summ_pinn = model_pinn.fit(epochs=140, lr=0.035, pde_weight=5e6, seed=42)
        pde_loss_pinn = sum(
            model_pinn.pde_residual(r, lam) ** 2 for r, lam in val_colloc
        ) / len(val_colloc)

        self.assertLess(pde_loss_pinn, pde_loss_data_only)
        self.assertLess(summ_pinn.mean_pde_residual, summ_data_only.mean_pde_residual)


if __name__ == "__main__":
    unittest.main()
