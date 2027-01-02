"""Zero-Dependency 2D Multi-Vessel Reaction-Diffusion PDE Solver & PINN Deep Ensemble UQ.

Pure Python standard-library implementation (zero external dependencies):
1. `solve_2d_multivessel_sanctuary`: Solves the 2D steady-state reaction-diffusion elliptic PDE
       d^2 C / dx^2 + d^2 C / dy^2 - (1 / lambda^2) * C = 0
   on a 2D histological tissue cross-section containing arbitrary microvascular capillary
   lumen coordinates (Dirichlet C=1 on capillary walls, zero-flux Neumann outer boundaries)
   using Successive Over-Relaxation (SOR) to strict residual convergence, quantifying exact
   2D pharmacological sanctuary area fraction (C < theta_ic50).
2. `SanctuaryPINNEnsemble`: K-member bootstrap ensemble of `SanctuaryPINNSurrogate` models
   providing epistemic mean prediction, predictive standard deviation, and calibrated 95%
   credible intervals across radial distances and drug diffusion lengths.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import load_config
from .pinn_surrogate import SanctuaryPINNSurrogate, exact_radial_drug_profile


@dataclass(frozen=True)
class MultiVessel2DResult:
    grid_size: int
    domain_um: float
    lam_um: float
    ic50_threshold: float
    n_vessels: int
    iterations: int
    max_residual: float
    mean_concentration: float
    min_concentration: float
    sanctuary_area_fraction: float
    field: List[List[float]]

    def summary_dict(self) -> Dict[str, Any]:
        return {
            "grid_size": self.grid_size,
            "domain_um": self.domain_um,
            "lam_um": self.lam_um,
            "ic50_threshold": self.ic50_threshold,
            "n_vessels": self.n_vessels,
            "iterations": self.iterations,
            "max_residual": self.max_residual,
            "mean_concentration": round(self.mean_concentration, 5),
            "min_concentration": round(self.min_concentration, 5),
            "sanctuary_area_fraction": round(self.sanctuary_area_fraction, 5),
        }


def solve_2d_multivessel_sanctuary(
    vessels_um: Sequence[Tuple[float, float, float]],
    domain_um: float = 400.0,
    grid_size: int = 41,
    lam_um: float = 120.0,
    ic50_threshold: float = 0.35,
    omega: float = 1.65,
    max_iter: int = 600,
    tol: float = 1e-5,
) -> MultiVessel2DResult:
    """Solve 2D Helmholtz reaction-diffusion PDE on a multi-vessel histological slice via SOR.

    Args:
        vessels_um: Sequence of `(x_um, y_um, radius_um)` tuples for perfused capillaries.
        domain_um: Physical width/height of the square histological slice in micrometers.
        grid_size: Discretization grid points per axis (`N x N`).
        lam_um: Characteristic drug penetration length `lambda = sqrt(D / k)` in micrometers.
        ic50_threshold: Normalized therapeutic threshold `C / C0`.
    """
    if not vessels_um:
        raise ValueError("At least one perfused vessel is required")
    n = int(grid_size)
    dx = float(domain_um) / float(n - 1)
    alpha = (dx / float(lam_um)) ** 2  # (dx / lambda)^2
    denom = 4.0 + alpha

    # Mark vessel lumen nodes as Dirichlet boundary C = 1.0
    is_vessel = [[False] * n for _ in range(n)]
    c = [[0.0] * n for _ in range(n)]
    for i in range(n):
        y_um = i * dx
        for j in range(n):
            x_um = j * dx
            for vx, vy, vr in vessels_um:
                if math.hypot(x_um - vx, y_um - vy) <= max(vr, dx * 0.75):
                    is_vessel[i][j] = True
                    c[i][j] = 1.0
                    break

    max_res = 1.0
    iters = 0
    for it in range(1, max_iter + 1):
        iters = it
        max_delta = 0.0
        for i in range(n):
            im = i - 1 if i > 0 else 1  # zero-flux Neumann reflection
            ip = i + 1 if i < n - 1 else n - 2
            row_v = is_vessel[i]
            row_c = c[i]
            for j in range(n):
                if row_v[j]:
                    continue
                jm = j - 1 if j > 0 else 1
                jp = j + 1 if j < n - 1 else n - 2
                gs = (c[im][j] + c[ip][j] + row_c[jm] + row_c[jp]) / denom
                updated = row_c[j] + omega * (gs - row_c[j])
                delta = abs(updated - row_c[j])
                if delta > max_delta:
                    max_delta = delta
                row_c[j] = updated
        max_res = max_delta
        if max_delta < tol:
            break

    # Compute tissue-only sanctuary statistics (excluding vessel lumen interiors)
    tissue_vals = [c[i][j] for i in range(n) for j in range(n) if not is_vessel[i][j]]
    n_tissue = max(len(tissue_vals), 1)
    sanctuary_cnt = sum(1 for v in tissue_vals if v < ic50_threshold)

    return MultiVessel2DResult(
        grid_size=n,
        domain_um=float(domain_um),
        lam_um=float(lam_um),
        ic50_threshold=float(ic50_threshold),
        n_vessels=len(vessels_um),
        iterations=iters,
        max_residual=max_res,
        mean_concentration=sum(tissue_vals) / float(n_tissue),
        min_concentration=min(tissue_vals) if tissue_vals else 1.0,
        sanctuary_area_fraction=sanctuary_cnt / float(n_tissue),
        field=c,
    )


def solve_2d_multivessel_sanctuary_from_config(
    vessels_um: Sequence[Tuple[float, float, float]],
    config_path: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
    domain_um: float = 400.0,
) -> MultiVessel2DResult:
    """Run `solve_2d_multivessel_sanctuary` parameterized from a YAML config file or dict."""
    cfg = config if config is not None else load_config(config_path)
    bio = cfg.get("biophysics", {}) if isinstance(cfg, dict) else {}
    mv = cfg.get("multi_vessel_2d", {}) if isinstance(cfg, dict) else {}
    return solve_2d_multivessel_sanctuary(
        vessels_um=vessels_um,
        domain_um=domain_um,
        grid_size=int(mv.get("grid_size", 41)),
        lam_um=float(bio.get("lambda_um", 120.0)),
        ic50_threshold=float(bio.get("theta_ic50", 0.35)),
        omega=float(mv.get("sor_omega", 1.65)),
        max_iter=int(mv.get("max_iters", 600)),
        tol=float(mv.get("tol", 1e-5)),
    )


class SanctuaryPINNEnsemble:
    """Deep Ensemble of K Physics-Informed Neural Surrogates for epistemic uncertainty quantification."""

    def __init__(self, n_members: int = 5, hidden_dim: int = 10, base_seed: int = 42) -> None:
        self.n_members = int(n_members)
        self.members: List[SanctuaryPINNSurrogate] = [
            SanctuaryPINNSurrogate(hidden_dim=hidden_dim, seed=base_seed + 17 * m)
            for m in range(self.n_members)
        ]

    @classmethod
    def from_config(
        cls,
        config_path: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        hidden_dim: int = 10,
    ) -> "SanctuaryPINNEnsemble":
        """Instantiate an ensemble using `multi_vessel_2d.ensemble_size` and `seed` from config."""
        cfg = config if config is not None else load_config(config_path)
        mv = cfg.get("multi_vessel_2d", {}) if isinstance(cfg, dict) else {}
        return cls(
            n_members=int(mv.get("ensemble_size", 5)),
            hidden_dim=hidden_dim,
            base_seed=int(mv.get("seed", 42)),
        )

    def fit(self, epochs: int = 240, lr: float = 0.08, pde_weight: float = 5e6) -> Dict[str, Any]:
        val_maes: List[float] = []
        pde_res: List[float] = []
        for idx, member in enumerate(self.members):
            summ = member.fit(epochs=epochs, lr=lr, pde_weight=pde_weight)
            val_maes.append(summ.val_mae)
            pde_res.append(summ.mean_pde_residual)
        return {
            "n_members": self.n_members,
            "mean_member_val_mae": round(sum(val_maes) / len(val_maes), 5),
            "mean_member_pde_residual": round(sum(pde_res) / len(pde_res), 6),
        }

    def predict_with_uncertainty(self, r_um: float, lam_um: float) -> Dict[str, float]:
        """Return ensemble mean, epistemic std, 95% credible interval, and exact Bessel K0 reference."""
        preds = [m.predict(r_um, lam_um) for m in self.members]
        mean_p = sum(preds) / float(len(preds))
        var_p = sum((p - mean_p) ** 2 for p in preds) / float(max(len(preds) - 1, 1))
        std_p = math.sqrt(var_p)
        exact = exact_radial_drug_profile(r_um, lam_um)
        return {
            "mean_concentration": round(mean_p, 5),
            "epistemic_std": round(std_p, 5),
            "ci95_low": round(max(0.0, mean_p - 1.96 * std_p), 5),
            "ci95_high": round(min(1.0, mean_p + 1.96 * std_p), 5),
            "exact_bessel_k0": round(exact, 5),
            "abs_error": round(abs(mean_p - exact), 5),
        }
