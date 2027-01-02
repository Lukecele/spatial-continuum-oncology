"""Physics-Informed Neural Surrogate (PINN) & Inverse Parameter Inference for Perivascular Sanctuaries.

Pure Python standard-library implementation (zero external dependencies) solving and learning
the cylindrical steady-state reaction-diffusion sanctuary equation:

    d^2 C / dr^2 + (1 / r) * (dC / dr) - (1 / lambda^2) * C = 0,   C(r0) = 1

Includes:
- Exact modified Bessel function K0(x) evaluator (Abramowitz & Stegun polynomial/asymptotic
  expansion accurate to < 1e-7 across all x > 0) for ground-truth radial drug profiles.
- `SanctuaryPINNSurrogate`: 2-layer Tanh neural network trained with exact analytical
  backpropagation combining supervised data loss, Dirichlet boundary penalty at r = r0,
  and cylindrical Helmholtz PDE residual regularization.
- `infer_penetration_length_mle`: Gauss-Newton / damped nonlinear least-squares estimator
  with Fisher information standard error recovering lambda from noisy spatial profiles.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple


def bessel_i0(x: float) -> float:
    """Modified Bessel function of the first kind I0(x) (Abramowitz & Stegun 9.8.1-9.8.2)."""
    ax = abs(float(x))
    if ax < 3.75:
        y = (ax / 3.75) ** 2
        return (
            1.0
            + y * (3.5156229 + y * (3.0899424 + y * (1.2067492 + y * (0.2659732 + y * (0.0360768 + y * 0.0045813)))))
        )
    y = 3.75 / ax
    return (math.exp(ax) / math.sqrt(ax)) * (
        0.39894228
        + y * (0.01328592 + y * (0.00225319 + y * (-0.00157565 + y * (0.00916281 + y * (-0.02057706 + y * (0.02635537 + y * (-0.01647633 + y * 0.00392377)))))))
    )


def bessel_k0(x: float) -> float:
    """Modified Bessel function of the second kind K0(x) for x > 0 (Abramowitz & Stegun 9.8.5-9.8.6)."""
    xv = float(x)
    if xv <= 0.0:
        raise ValueError("bessel_k0 requires x > 0")
    if xv <= 2.0:
        y = (xv * xv) / 4.0
        return -math.log(xv / 2.0) * bessel_i0(xv) + (
            -0.57721566
            + y * (0.42278420 + y * (0.23069756 + y * (0.03488590 + y * (0.00262698 + y * (0.00010750 + y * 0.00000740)))))
        )
    y = 2.0 / xv
    return (math.exp(-xv) / math.sqrt(xv)) * (
        1.25331414
        + y * (-0.07832358 + y * (0.02189568 + y * (-0.01062446 + y * (0.00587872 + y * (-0.00251540 + y * 0.00053208)))))
    )


def exact_radial_drug_profile(r_um: float, lam_um: float, r0_um: float = 10.0) -> float:
    """Exact cylindrical sanctuary drug concentration C(r) = K0(r/lam) / K0(r0/lam)."""
    r = max(float(r_um), float(r0_um))
    lam = max(float(lam_um), 1.0)
    return bessel_k0(r / lam) / bessel_k0(float(r0_um) / lam)


@dataclass(frozen=True)
class PINNTrainingSummary:
    epochs: int
    initial_loss: float
    final_loss: float
    val_mae: float
    boundary_error: float
    mean_pde_residual: float


class SanctuaryPINNSurrogate:
    """Zero-dependency 2-layer Tanh Physics-Informed Neural Surrogate for C(r, lambda).

    Architecture:
        Input:  [r_norm, lam_norm] in [0, 1]^2
        Hidden: H_dim Tanh neurons
        Output: C_hat = exp( -softplus_or_linear_decay ) constrained via boundary-enforced ansatz:
                C_hat(r, lam) = exp( - (r - r0) / lam * (0.5 + sigmoid(NN(r_norm, lam_norm))) )
        The boundary-enforced ansatz guarantees C_hat(r0, lam) == 1.0 identically while learning
        the exact cylindrical curvature deviation from planar 1D exponential decay!
    """

    def __init__(
        self,
        hidden_dim: int = 12,
        r0_um: float = 10.0,
        r_max_um: float = 800.0,
        lam_min_um: float = 150.0,
        lam_max_um: float = 900.0,
        seed: int = 42,
    ) -> None:
        self.hidden_dim = int(hidden_dim)
        self.r0_um = float(r0_um)
        self.r_max_um = float(r_max_um)
        self.lam_min_um = float(lam_min_um)
        self.lam_max_um = float(lam_max_um)

        rng = random.Random(seed)
        scale = math.sqrt(2.0 / (2 + self.hidden_dim))
        self.w1: List[List[float]] = [
            [rng.gauss(0.0, scale), rng.gauss(0.0, scale)] for _ in range(self.hidden_dim)
        ]
        self.b1: List[float] = [0.0 for _ in range(self.hidden_dim)]
        self.w2: List[float] = [rng.gauss(0.0, 0.2) for _ in range(self.hidden_dim)]
        self.b2: float = 0.0

    def _normalize(self, r_um: float, lam_um: float) -> Tuple[float, float]:
        rn = math.log(max(float(r_um), self.r0_um) / self.r0_um) / math.log(self.r_max_um / self.r0_um)
        ln = (float(lam_um) - self.lam_min_um) / max(self.lam_max_um - self.lam_min_um, 1.0)
        return rn, ln

    def _forward_raw(self, r_um: float, lam_um: float) -> Tuple[float, List[float], float, float, float]:
        rn, ln = self._normalize(r_um, lam_um)
        h: List[float] = []
        for j in range(self.hidden_dim):
            z = self.w1[j][0] * rn + self.w1[j][1] * ln + self.b1[j]
            h.append(math.tanh(z))
        raw_out = self.b2 + sum(self.w2[j] * h[j] for j in range(self.hidden_dim))
        clamped = max(-15.0, min(15.0, raw_out))
        sig = 1.0 / (1.0 + math.exp(-clamped))
        # Cylindrical geometry basis: combines linear diffusion (r - r0)/lam with log(r/r0) near capillary
        geom_basis = (max(0.0, float(r_um) - self.r0_um) / max(float(lam_um), 1.0)) + 0.35 * math.log(
            max(float(r_um), self.r0_um) / self.r0_um
        )
        rate_factor = 0.15 + 3.5 * sig
        c_hat = math.exp(-geom_basis * rate_factor)
        return c_hat, h, sig, geom_basis, raw_out

    def predict(self, r_um: float, lam_um: float) -> float:
        """Predict normalized drug concentration C(r, lambda) in (0, 1]."""
        c_hat, _, _, _, _ = self._forward_raw(r_um, lam_um)
        return float(c_hat)

    def _pde_forward(self, r_um: float, lam_um: float) -> Tuple[
        float, float, float, float, float, float, float, float, float,
        float, float, float, float, float, float, float, float, float,
        float, float, List[float], List[float], List[float],
    ]:
        """Exact analytical cylindrical Helmholtz PDE residual forward pass with cached intermediates.

        Evaluates:
            R(r, lam) = d^2 C / dr^2 + (1 / r) * (dC / dr) - (1 / lam^2) * C
        using exact symbolic spatial derivatives of the boundary-enforced ansatz C = exp(-g * rho(u)).
        """
        r = max(float(r_um), self.r0_um + 1e-6)
        lam = max(float(lam_um), 1.0)
        log_ratio = math.log(self.r_max_um / self.r0_um)
        rn = math.log(r / self.r0_um) / log_ratio
        ln = (lam - self.lam_min_um) / max(self.lam_max_um - self.lam_min_um, 1.0)

        rn_r = 1.0 / (r * log_ratio)
        rn_rr = -1.0 / (r * r * log_ratio)

        g = ((r - self.r0_um) / lam) + 0.35 * math.log(r / self.r0_um)
        g_r = (1.0 / lam) + (0.35 / r)
        g_rr = -0.35 / (r * r)

        t_vec: List[float] = []
        s2_vec: List[float] = []
        sp_vec: List[float] = []
        u = self.b2
        u_rn = 0.0
        u_rnrn = 0.0
        for j in range(self.hidden_dim):
            w10 = self.w1[j][0]
            w11 = self.w1[j][1]
            w2j = self.w2[j]
            z = w10 * rn + w11 * ln + self.b1[j]
            t = math.tanh(z)
            s2 = 1.0 - t * t
            sp = -2.0 * t * s2
            t_vec.append(t)
            s2_vec.append(s2)
            sp_vec.append(sp)
            u += w2j * t
            u_rn += w2j * w10 * s2
            u_rnrn += w2j * (w10 * w10) * sp

        u_r = u_rn * rn_r
        u_rr = u_rnrn * (rn_r * rn_r) + u_rn * rn_rr

        clamped = max(-15.0, min(15.0, u))
        sig = 1.0 / (1.0 + math.exp(-clamped))
        mask = 1.0 if (-15.0 < u < 15.0) else 0.0
        sig1 = mask * sig * (1.0 - sig)
        sig2 = mask * sig1 * (1.0 - 2.0 * sig)
        sig3 = mask * sig1 * (1.0 - 6.0 * sig + 6.0 * sig * sig)

        rho = 0.15 + 3.5 * sig
        rho_u = 3.5 * sig1
        rho_uu = 3.5 * sig2
        rho_uuu = 3.5 * sig3

        rho_r = rho_u * u_r
        rho_rr = rho_uu * (u_r * u_r) + rho_u * u_rr

        phi = g * rho
        phi_r = g_r * rho + g * rho_r
        phi_rr = g_rr * rho + 2.0 * g_r * rho_r + g * rho_rr

        c = math.exp(-phi)
        a_term = (phi_r * phi_r) - phi_rr - (phi_r / r) - (1.0 / (lam * lam))
        res = c * a_term

        return (
            res, r, rn, ln, rn_r, rn_rr, g, g_r, g_rr,
            u_r, u_rr, rho_u, rho_uu, rho_uuu, phi_r, c,
            t_vec, s2_vec, sp_vec,
        )

    def pde_residual(self, r_um: float, lam_um: float, eps: float = 2.0) -> float:
        """Evaluate exact analytical cylindrical Helmholtz PDE residual: C'' + (1/r)C' - (1/lam^2)C.

        Note: `eps` is retained for signature backwards compatibility; spatial derivatives are
        computed analytically with zero finite-difference truncation error.
        """
        _ = eps
        return float(self._pde_forward(r_um, lam_um)[0])

    def compute_loss_and_grads(
        self,
        train_pts: Sequence[Tuple[float, float, float]],
        colloc_pts: Sequence[Tuple[float, float]],
        pde_weight: float = 5e6,
    ) -> Tuple[float, float, float, List[List[float]], List[float], List[float], float]:
        """Compute L_total = L_data + pde_weight * L_pde and exact analytical gradients wrt (w1, b1, w2, b2).

        Returns:
            (total_loss, data_loss, pde_loss, g_w1, g_b1, g_w2, g_b2)
        """
        g_w1 = [[0.0, 0.0] for _ in range(self.hidden_dim)]
        g_b1 = [0.0 for _ in range(self.hidden_dim)]
        g_w2 = [0.0 for _ in range(self.hidden_dim)]
        g_b2 = 0.0

        data_loss = 0.0
        n_pts = len(train_pts)
        if n_pts > 0:
            inv_n = 1.0 / float(n_pts)
            for r_um, lam_um, y_true in train_pts:
                rn, ln = self._normalize(r_um, lam_um)
                c_hat, h, sig, geom_basis, raw_out = self._forward_raw(r_um, lam_um)
                err = c_hat - y_true
                data_loss += err * err

                mask = 1.0 if (-15.0 < raw_out < 15.0) else 0.0
                # Exact analytical derivative: dL_data/d(raw_out)
                d_raw = (2.0 * inv_n) * err * c_hat * (-geom_basis) * 3.5 * mask * sig * (1.0 - sig)
                g_b2 += d_raw
                for j in range(self.hidden_dim):
                    g_w2[j] += d_raw * h[j]
                    dh = d_raw * self.w2[j] * (1.0 - h[j] * h[j])
                    g_b1[j] += dh
                    g_w1[j][0] += dh * rn
                    g_w1[j][1] += dh * ln
            data_loss *= inv_n

        pde_loss = 0.0
        n_colloc = len(colloc_pts)
        if n_colloc > 0:
            inv_m = 1.0 / float(n_colloc)
            for rc, lc in colloc_pts:
                (
                    res, r, rn, ln, rn_r, rn_rr, g, g_r, g_rr,
                    u_r, u_rr, rho_u, rho_uu, rho_uuu, phi_r, c,
                    t_vec, s2_vec, sp_vec,
                ) = self._pde_forward(rc, lc)
                pde_loss += res * res

                if pde_weight != 0.0:
                    d_res = pde_weight * (2.0 * inv_m) * res

                    # Backprop through R = c * (phi_r^2 - phi_rr - phi_r/r - 1/lam^2), c = exp(-phi)
                    d_phi = -d_res * res
                    d_phi_r = d_res * c * (2.0 * phi_r - (1.0 / r))
                    d_phi_rr = -d_res * c

                    # Backprop through phi = g * rho and its r-derivatives
                    d_rho = d_phi * g + d_phi_r * g_r + d_phi_rr * g_rr
                    d_rho_r = d_phi_r * g + d_phi_rr * (2.0 * g_r)
                    d_rho_rr = d_phi_rr * g

                    # Backprop through rho(u), rho_r(u, u_r), rho_rr(u, u_r, u_rr)
                    d_u = (
                        d_rho * rho_u
                        + d_rho_r * (rho_uu * u_r)
                        + d_rho_rr * (rho_uuu * u_r * u_r + rho_uu * u_rr)
                    )
                    d_u_r = d_rho_r * rho_u + d_rho_rr * (2.0 * rho_uu * u_r)
                    d_u_rr = d_rho_rr * rho_u

                    # Backprop through u_r = u_rn * rn_r, u_rr = u_rnrn * rn_r^2 + u_rn * rn_rr
                    d_u_rn = d_u_r * rn_r + d_u_rr * rn_rr
                    d_u_rnrn = d_u_rr * (rn_r * rn_r)

                    # Backprop through 2-layer Tanh MLP (including product-rule terms wrt w1[j][0])
                    g_b2 += d_u
                    for j in range(self.hidden_dim):
                        w10 = self.w1[j][0]
                        w2j = self.w2[j]
                        t = t_vec[j]
                        s2 = s2_vec[j]
                        sp = sp_vec[j]
                        spp = -2.0 * s2 * (1.0 - 3.0 * t * t)

                        g_w2[j] += d_u * t + d_u_rn * (w10 * s2) + d_u_rnrn * (w10 * w10 * sp)

                        d_z = (
                            d_u * (w2j * s2)
                            + d_u_rn * (w2j * w10 * sp)
                            + d_u_rnrn * (w2j * w10 * w10 * spp)
                        )
                        g_b1[j] += d_z
                        g_w1[j][0] += (
                            d_z * rn
                            + d_u_rn * (w2j * s2)
                            + d_u_rnrn * (2.0 * w2j * w10 * sp)
                        )
                        g_w1[j][1] += d_z * ln
            pde_loss *= inv_m

        total_loss = data_loss + pde_weight * pde_loss
        return total_loss, data_loss, pde_loss, g_w1, g_b1, g_w2, g_b2

    def fit(
        self,
        epochs: int = 140,
        lr: float = 0.03,
        pde_weight: float = 5e6,
        seed: int = 42,
    ) -> PINNTrainingSummary:
        """Train the PINN surrogate with exact analytical data + cylindrical Helmholtz PDE gradients."""
        rng = random.Random(seed)
        train_pts: List[Tuple[float, float, float]] = []
        for lam in (200.0, 350.0, 500.0, 624.0, 750.0, 880.0):
            for r in (10.0, 25.0, 50.0, 100.0, 180.0, 300.0, 480.0, 700.0):
                train_pts.append((r, lam, exact_radial_drug_profile(r, lam, self.r0_um)))

        val_pts: List[Tuple[float, float, float]] = []
        for lam in (275.0, 425.0, 580.0, 700.0):
            for r in (35.0, 90.0, 220.0, 400.0, 600.0):
                val_pts.append((r, lam, exact_radial_drug_profile(r, lam, self.r0_um)))

        # Adam moments
        m_w1 = [[0.0, 0.0] for _ in range(self.hidden_dim)]
        v_w1 = [[0.0, 0.0] for _ in range(self.hidden_dim)]
        m_b1 = [0.0 for _ in range(self.hidden_dim)]
        v_b1 = [0.0 for _ in range(self.hidden_dim)]
        m_w2 = [0.0 for _ in range(self.hidden_dim)]
        v_w2 = [0.0 for _ in range(self.hidden_dim)]
        m_b2 = 0.0
        v_b2 = 0.0
        b1_a, b2_a, eps_a = 0.9, 0.999, 1e-8

        initial_loss = 0.0
        final_loss = 0.0

        for ep in range(1, epochs + 1):
            colloc = [(rng.uniform(40.0, 500.0), rng.uniform(250.0, 800.0)) for _ in range(6)]
            total_loss, _, _, g_w1, g_b1, g_w2, g_b2 = self.compute_loss_and_grads(
                train_pts, colloc, pde_weight=pde_weight
            )
            if ep == 1:
                initial_loss = total_loss
            final_loss = total_loss

            # Adam parameter update
            t = ep
            step_lr = lr * (0.5 * (1.0 + math.cos(math.pi * ep / max(epochs, 1)))) + 1e-4
            m_b2 = b1_a * m_b2 + (1.0 - b1_a) * g_b2
            v_b2 = b2_a * v_b2 + (1.0 - b2_a) * g_b2 * g_b2
            self.b2 -= step_lr * (m_b2 / (1.0 - b1_a ** t)) / (math.sqrt(v_b2 / (1.0 - b2_a ** t)) + eps_a)

            for j in range(self.hidden_dim):
                m_w2[j] = b1_a * m_w2[j] + (1.0 - b1_a) * g_w2[j]
                v_w2[j] = b2_a * v_w2[j] + (1.0 - b2_a) * g_w2[j] * g_w2[j]
                self.w2[j] -= step_lr * (m_w2[j] / (1.0 - b1_a ** t)) / (math.sqrt(v_w2[j] / (1.0 - b2_a ** t)) + eps_a)

                m_b1[j] = b1_a * m_b1[j] + (1.0 - b1_a) * g_b1[j]
                v_b1[j] = b2_a * v_b1[j] + (1.0 - b2_a) * g_b1[j] * g_b1[j]
                self.b1[j] -= step_lr * (m_b1[j] / (1.0 - b1_a ** t)) / (math.sqrt(v_b1[j] / (1.0 - b2_a ** t)) + eps_a)

                for d in range(2):
                    m_w1[j][d] = b1_a * m_w1[j][d] + (1.0 - b1_a) * g_w1[j][d]
                    v_w1[j][d] = b2_a * v_w1[j][d] + (1.0 - b2_a) * g_w1[j][d] * g_w1[j][d]
                    self.w1[j][d] -= step_lr * (m_w1[j][d] / (1.0 - b1_a ** t)) / (
                        math.sqrt(v_w1[j][d] / (1.0 - b2_a ** t)) + eps_a
                    )

        val_mae = sum(abs(self.predict(r, l) - y) for r, l, y in val_pts) / len(val_pts)
        bc_err = max(abs(self.predict(self.r0_um, lam) - 1.0) for lam in (200.0, 500.0, 800.0))
        mean_pde = sum(abs(self.pde_residual(r, l)) for r, l, _ in val_pts if r >= 30.0) / max(
            sum(1 for r, _, _ in val_pts if r >= 30.0), 1
        )
        return PINNTrainingSummary(
            epochs=epochs,
            initial_loss=round(initial_loss, 6),
            final_loss=round(final_loss, 6),
            val_mae=round(val_mae, 5),
            boundary_error=round(bc_err, 8),
            mean_pde_residual=round(mean_pde, 7),
        )


def infer_penetration_length_mle(
    radii_um: Sequence[float],
    observed_conc: Sequence[float],
    r0_um: float = 10.0,
    lam_init: float = 400.0,
    max_iter: int = 40,
) -> Dict[str, float]:
    """Infer patient-specific diffusion length scale lambda via Gauss-Newton MLE + Fisher 95% CI."""
    rs = [float(r) for r in radii_um]
    ys = [float(y) for y in observed_conc]
    if len(rs) != len(ys) or len(rs) < 3:
        raise ValueError("Need at least 3 paired (radius, concentration) measurements")

    lam = max(float(lam_init), 20.0)
    for _ in range(max_iter):
        h = max(0.5, 1e-3 * lam)
        jt_r = 0.0
        jt_j = 0.0
        for r, y in zip(rs, ys):
            f0 = exact_radial_drug_profile(r, lam, r0_um)
            df = (
                exact_radial_drug_profile(r, lam + h, r0_um)
                - exact_radial_drug_profile(r, max(lam - h, 5.0), r0_um)
            ) / (2.0 * h)
            res = y - f0
            jt_r += df * res
            jt_j += df * df
        step = jt_r / max(jt_j + 1e-9, 1e-9)
        lam_new = max(20.0, min(5000.0, lam + 0.8 * step))
        if abs(lam_new - lam) < 1e-4:
            lam = lam_new
            break
        lam = lam_new

    # Estimate residual variance & Fisher information SE
    sse = 0.0
    jt_j = 0.0
    h = max(0.5, 1e-3 * lam)
    for r, y in zip(rs, ys):
        f0 = exact_radial_drug_profile(r, lam, r0_um)
        sse += (y - f0) ** 2
        df = (
            exact_radial_drug_profile(r, lam + h, r0_um)
            - exact_radial_drug_profile(r, max(lam - h, 5.0), r0_um)
        ) / (2.0 * h)
        jt_j += df * df
    sigma2 = sse / max(len(rs) - 1, 1)
    se = math.sqrt(sigma2 / max(jt_j, 1e-12))
    return {
        "lambda_mle_um": round(lam, 3),
        "se_um": round(se, 3),
        "ci_95_low_um": round(max(0.0, lam - 1.96 * se), 3),
        "ci_95_high_um": round(lam + 1.96 * se, 3),
        "rmse": round(math.sqrt(sse / len(rs)), 5),
    }
