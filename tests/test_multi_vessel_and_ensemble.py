"""Zero-dependency tests for 2D Multi-Vessel Reaction-Diffusion PDE Solver & PINN Deep Ensemble."""

import unittest

from spatial_continuum.multi_vessel_2d import (
    SanctuaryPINNEnsemble,
    solve_2d_multivessel_sanctuary,
)


class TestMultiVessel2DAndPINNEnsemble(unittest.TestCase):
    def test_2d_multivessel_solver_converges_and_obeys_vessel_density_physics(self) -> None:
        # Hypovascular tissue: 1 central capillary -> large sanctuary area
        hypo = solve_2d_multivessel_sanctuary(
            vessels_um=[(200.0, 200.0, 12.0)],
            domain_um=400.0,
            grid_size=35,
            lam_um=90.0,
            ic50_threshold=0.35,
        )
        # Hypervascular tissue: 5 well-distributed capillaries -> drastically smaller sanctuary
        hyper = solve_2d_multivessel_sanctuary(
            vessels_um=[
                (80.0, 80.0, 12.0),
                (320.0, 80.0, 12.0),
                (200.0, 200.0, 12.0),
                (80.0, 320.0, 12.0),
                (320.0, 320.0, 12.0),
            ],
            domain_um=400.0,
            grid_size=35,
            lam_um=90.0,
            ic50_threshold=0.35,
        )

        self.assertLess(hypo.max_residual, 1e-4)
        self.assertLess(hyper.max_residual, 1e-4)
        self.assertGreater(hypo.sanctuary_area_fraction, hyper.sanctuary_area_fraction + 0.25)
        self.assertGreater(hyper.mean_concentration, hypo.mean_concentration + 0.15)

    def test_pinn_deep_ensemble_accuracy_and_uncertainty(self) -> None:
        ens = SanctuaryPINNEnsemble(n_members=3, hidden_dim=8, base_seed=42)
        summary = ens.fit(epochs=180, lr=0.08)
        self.assertLess(summary["mean_member_val_mae"], 0.04)

        pred = ens.predict_with_uncertainty(r_um=165.0, lam_um=624.0)
        self.assertLess(pred["abs_error"], 0.04)
        self.assertGreaterEqual(pred["epistemic_std"], 0.0)
        self.assertLessEqual(pred["ci95_low"], pred["mean_concentration"])
        self.assertGreaterEqual(pred["ci95_high"], pred["mean_concentration"])


if __name__ == "__main__":
    unittest.main()
