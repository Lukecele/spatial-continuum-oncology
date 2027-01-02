#!/usr/bin/env python3
"""
Vectorized Mechanistic Head-to-Head Superiority Benchmark:
SG-ADAURA / Spatial-Genomic Oncology Continuum Framework
vs.
Current Standard of Care (Standard ADAURA 36-Month Cessation)

Derives patient-level 5-year disease-free survival directly from the cylindrical
Bessel K0 reaction-diffusion drug-penetration profile C(r) = C0 * K0(r/lam) / K0(r0/lam),
cylindrical sanctuary volume fraction, cytostatic G0/G1 persister dynamics, and
stochastic evolutionary emergence of acquired resistance under TKI selection.
"""

from __future__ import annotations

import json
import math
import os
import numpy as np
from scipy.special import kn


PROTOCOLS = {
    "Arm0_Observation": {
        "name": "Arm 0: Placebo / Historical Observation",
        "desc": "No adjuvant TKI. Resected micrometastases regrow uninhibited.",
    },
    "Arm1_Standard_ADAURA": {
        "name": "Arm 1: Standard ADAURA (Current SOC)",
        "desc": "Universal 36-month Osimertinib 80mg, followed by planned blanket cessation.",
    },
    "Arm2_Continuous_Indefinite": {
        "name": "Arm 2: Continuous Indefinite Osimertinib (Arm B1)",
        "desc": "Osimertinib 80mg maintained continuously for 5 years without vascular remodeling.",
    },
    "Arm3_InSituGame_Adaptive": {
        "name": "Arm 3: InSituGame Adaptive Pulsed Therapy (Arm B2)",
        "desc": "MRD-guided intermittent cycling exploiting competitive suppression.",
    },
    "Arm4_SG_ADAURA_Stratified": {
        "name": "Arm 4: SG-ADAURA Stratified Protocol (Vascular Remodeling)",
        "desc": "Tier 1: Planned Month 36 cessation. Tier 3: Anti-VEGFR2 vascular normalization consolidation.",
    },
}


def logrank_test(
    t1: np.ndarray, e1: np.ndarray, t2: np.ndarray, e2: np.ndarray
) -> tuple[float, float]:
    """Exact Mantel-Haenszel two-sample log-rank test (chi-square 1 df, two-sided p)."""
    event_times = np.unique(np.concatenate([t1[e1], t2[e2]]))
    obs1 = 0.0
    exp1 = 0.0
    var1 = 0.0
    for tm in event_times:
        n1 = float(np.sum(t1 >= tm))
        n2 = float(np.sum(t2 >= tm))
        d1 = float(np.sum((t1 == tm) & e1))
        d2 = float(np.sum((t2 == tm) & e2))
        n = n1 + n2
        d = d1 + d2
        if n > 1.0 and d > 0.0:
            obs1 += d1
            exp1 += d * (n1 / n)
            var1 += (n1 * n2 * d * (n - d)) / (n * n * (n - 1.0))
    if var1 <= 0.0:
        return 0.0, 1.0
    chi2 = ((obs1 - exp1) ** 2) / var1
    z = math.sqrt(chi2)
    p_val = math.erfc(z / math.sqrt(2.0))
    return chi2, p_val


def generate_virtual_cohort(
    n_cohort: int = 500, nr: int = 25, seed: int = 42
) -> dict[str, np.ndarray]:
    """Generate deterministic paired counterfactual NSCLC cohort with Bessel K0 drug profiles."""
    rng = np.random.default_rng(seed)
    r0 = 10.0          # Capillary lumen radius (um)
    c0_free = 28.62    # Unbound osimertinib concentration at capillary wall (nM)
    ic50 = 10.0        # Cytocidal IC50 threshold (nM)

    # Real-world NSCLC histologic tier proportions (MSKCC / ADAURA)
    tiers = rng.choice(["Tier1_LowCRI", "Tier3_HighCRI"], size=n_cohort, p=[0.42, 0.58])
    is_t3 = tiers == "Tier3_HighCRI"

    # Patient-specific tumor cord geometry (r_cord) and interstitial diffusion length (lambda)
    r_cord = np.where(
        is_t3,
        np.clip(rng.normal(205.0, 18.0, size=n_cohort), 165.0, 250.0),
        np.clip(rng.normal(115.0, 28.0, size=n_cohort), 50.0, 185.0),
    )
    lam = np.where(
        is_t3,
        np.clip(rng.normal(590.0, 85.0, size=n_cohort), 340.0, 800.0),
        np.clip(rng.normal(680.0, 75.0, size=n_cohort), 450.0, 950.0),
    )

    # Patient-specific adenocarcinoma volume doubling time (Detterbeck et al., mean 24.6 d)
    td_days = np.clip(rng.normal(24.6, 4.5, size=n_cohort), 14.0, 40.0)
    rho0 = 10.0 ** rng.uniform(-2.6, -1.9, size=n_cohort)

    # Biological heterogeneity in anti-VEGFR2 vascular normalization IFP collapse gain
    vn_gain = np.clip(rng.normal(2.25, 0.45, size=n_cohort), 1.00, 3.30)

    # Exponential threshold for stochastic Poisson resistance-mutation emergence
    mut_thresh = -np.log(np.clip(rng.uniform(0.0, 1.0, size=n_cohort), 1e-12, 1.0))

    # Cylindrical radial grid [r0, r_cord] and annular volume weights proportional to 2*pi*r*dr
    u_grid = np.linspace(0.0, 1.0, nr)[None, :]
    r_grid = r0 + (r_cord[:, None] - r0) * u_grid
    w_vol = r_grid / np.sum(r_grid, axis=1, keepdims=True)

    # Exact cylindrical Bessel K0 radial drug-penetration profiles
    c_base = c0_free * (kn(0, r_grid / lam[:, None]) / kn(0, r0 / lam[:, None]))
    lam_vn = lam * vn_gain
    c_vn = c0_free * (kn(0, r_grid / lam_vn[:, None]) / kn(0, r0 / lam_vn[:, None]))

    sanctuary_frac_base = np.sum(w_vol * (c_base < ic50), axis=1)
    sanctuary_frac_vn = np.sum(w_vol * (c_vn < ic50), axis=1)

    return {
        "tiers": tiers,
        "is_t3": is_t3,
        "r_grid": r_grid,
        "w_vol": w_vol,
        "td_days": td_days,
        "rho0": rho0,
        "mut_thresh": mut_thresh,
        "c_base": c_base,
        "c_vn": c_vn,
        "sanctuary_frac_base": sanctuary_frac_base,
        "sanctuary_frac_vn": sanctuary_frac_vn,
    }


def simulate_protocol_mechanistic(
    proto_key: str, cohort: dict[str, np.ndarray], dt: float = 5.0
) -> dict[str, np.ndarray]:
    """Simulate 5-year (1,825-day) spatial reaction-diffusion survival dynamics for a protocol."""
    is_t3 = cohort["is_t3"]
    w_vol = cohort["w_vol"]
    c_base = cohort["c_base"]
    c_vn = cohort["c_vn"]
    mut_thresh = cohort["mut_thresh"]
    n_cohort, nr = w_vol.shape

    ic50 = 10.0
    ic50_4 = ic50 ** 4
    c_cyto = 2.0
    horizon_days = 1825.0
    n_steps = int(round(horizon_days / dt))
    cessation_day = 36.0 * 30.4375

    g0_1d = math.log(2.0) / cohort["td_days"]
    g0 = g0_1d[:, None]
    rho0 = cohort["rho0"][:, None]

    # Spatially resolved sensitive (S) and cytostatic sanctuary persister (P) densities + invasive R
    S = np.broadcast_to(rho0 * 0.85, (n_cohort, nr)).copy()
    P = np.broadcast_to(rho0 * 0.15, (n_cohort, nr)).copy()
    R = np.zeros(n_cohort, dtype=np.float64)

    relapse_day = np.full(n_cohort, np.nan, dtype=np.float64)
    dose_days = np.zeros(n_cohort, dtype=np.float64)
    active_drug = np.ones(n_cohort, dtype=bool)
    cum_mut = np.zeros(n_cohort, dtype=np.float64)
    mut_emerged = np.zeros(n_cohort, dtype=bool)
    zero_conc = np.zeros((n_cohort, nr), dtype=np.float64)

    for step in range(n_steps):
        t = step * dt

        if proto_key == "Arm0_Observation":
            on_drug = np.zeros(n_cohort, dtype=bool)
            conc = zero_conc
        elif proto_key == "Arm1_Standard_ADAURA":
            on_drug = np.full(n_cohort, t < cessation_day, dtype=bool)
            conc = c_base if (t < cessation_day) else zero_conc
        elif proto_key == "Arm2_Continuous_Indefinite":
            on_drug = np.ones(n_cohort, dtype=bool)
            conc = c_base
        elif proto_key == "Arm3_InSituGame_Adaptive":
            cur_burden = np.sum(w_vol * (S + P), axis=1) + R
            turn_off = active_drug & (cur_burden < 0.0025) & (t >= 365.0)
            turn_on = (~active_drug) & (cur_burden > 0.008)
            active_drug = (active_drug & (~turn_off)) | turn_on
            on_drug = active_drug
            conc = np.where(on_drug[:, None], c_base, 0.0)
        elif proto_key == "Arm4_SG_ADAURA_Stratified":
            # Tier 1 stops at Month 36; Tier 3 receives vascular normalization consolidation (Months 0-36)
            on_drug = np.full(n_cohort, t < cessation_day, dtype=bool)
            conc = np.where(is_t3[:, None], c_vn, c_base) if (t < cessation_day) else zero_conc
        else:
            raise ValueError(f"Unknown protocol key: {proto_key}")

        dose_days += np.where(on_drug, dt, 0.0)

        # Cylindrical Bessel K0-driven pharmacodynamics
        c2 = conc * conc
        c4 = c2 * c2
        hill = c4 / (ic50_4 + c4)
        prolif_S = g0 / (1.0 + c2 / (c_cyto * c_cyto))
        kill_S = 0.036 * hill

        # Sub-IC50 cytostatic sanctuary (C_cyto <= C < IC50) shelters dormant G0/G1 persisters
        in_sanct = (conc >= c_cyto) & (conc < ic50)
        kill_P = np.where(conc >= ic50, 0.020 * hill, 0.0002)
        s_to_p = np.where(in_sanct, 0.028, 0.0)
        p_to_s = np.where(conc < c_cyto, 0.065, 0.0)

        # Stochastic resistance mutation hazard scales with surviving sanctuary reservoir under TKI
        surv_sanct = np.sum(w_vol * (S + P) * in_sanct, axis=1)
        cum_mut += np.where(on_drug & (~mut_emerged), 0.14 * surv_sanct * dt, 0.0)
        newly_mut = (~mut_emerged) & (cum_mut >= mut_thresh)
        if np.any(newly_mut):
            mut_emerged |= newly_mut
            R[newly_mut] = 2e-4

        # Competitive suppression of resistant clone when sensitive cells expand off-drug
        sp_mean = np.sum(w_vol * (S + P), axis=1)
        prolif_R = g0_1d * np.where(on_drug, 0.45, 0.15)
        comp_R = np.maximum(0.0, 1.0 - R - 2.5 * sp_mean)
        R = np.clip(
            R + (prolif_R * comp_R * R - np.where(~on_drug, 0.004 * sp_mean * R, 0.0)) * dt,
            0.0,
            1.0,
        )

        cap = np.maximum(0.0, 1.0 - (S + P) - R[:, None])
        S = np.clip(S + ((prolif_S * cap - kill_S - s_to_p) * S + p_to_s * P) * dt, 0.0, 1.0)
        P = np.clip(P + (s_to_p * S - (kill_P + p_to_s) * P) * dt, 0.0, 1.0)

        # Discrete single-cell extinction floor
        S[S < 1e-7] = 0.0
        P[P < 1e-7] = 0.0
        R[R < 1e-7] = 0.0

        tot_burden = np.sum(w_vol * (S + P), axis=1) + R
        newly_rel = np.isnan(relapse_day) & (tot_burden >= 0.15)
        relapse_day[newly_rel] = t

    is_relapse = ~np.isnan(relapse_day)
    time_days = np.where(is_relapse, relapse_day, horizon_days)
    dose_pct = (dose_days / horizon_days) * 100.0
    return {
        "relapse": is_relapse,
        "time_days": time_days,
        "time_months": time_days / 30.4375,
        "dose_pct": dose_pct,
    }


def main() -> None:
    print("=" * 85)
    print("🔬 MECHANISTIC BESSEL K0 HEAD-TO-HEAD SUPERIORITY BENCHMARK")
    print("   SG-ADAURA Spatial-Genomic Continuum vs. Standard ADAURA Protocol")
    print("=" * 85)

    n_cohort = 500
    cohort = generate_virtual_cohort(n_cohort=n_cohort, nr=25, seed=42)
    is_t3 = cohort["is_t3"]
    print(
        f"⚙️  Cohort N = {n_cohort} | Mean Cylindrical Sanctuary Fraction: "
        f"Tier 1 = {cohort['sanctuary_frac_base'][~is_t3].mean() * 100.0:.1f}%, "
        f"Tier 3 = {cohort['sanctuary_frac_base'][is_t3].mean() * 100.0:.1f}% "
        f"(Post-VN Tier 3 = {cohort['sanctuary_frac_vn'][is_t3].mean() * 100.0:.1f}%)"
    )

    all_results = {pk: simulate_protocol_mechanistic(pk, cohort) for pk in PROTOCOLS}
    print("✓ Completed mechanistic Bessel K0 reaction-diffusion simulations across 5 arms.")

    soc = all_results["Arm1_Standard_ADAURA"]
    soc_events = soc["relapse"]
    soc_times = soc["time_days"]
    soc_event_count = int(np.sum(soc_events))
    soc_total_time = float(np.sum(soc_times))
    rate_soc = soc_event_count / soc_total_time

    summary_rows = []
    for pk in PROTOCOLS:
        res = all_results[pk]
        events = res["relapse"]
        times = res["time_days"]
        doses = res["dose_pct"]

        n_events = int(np.sum(events))
        dfs_overall = (1.0 - n_events / n_cohort) * 100.0
        dfs_t1 = (1.0 - float(np.mean(events[~is_t3]))) * 100.0
        dfs_t3 = (1.0 - float(np.mean(events[is_t3]))) * 100.0
        mean_dose = float(np.mean(doses))

        t3_rel_months = res["time_months"][is_t3 & events]
        median_t3_relapse_months = (
            round(float(np.median(t3_rel_months)), 2) if len(t3_rel_months) > 0 else None
        )

        if pk == "Arm1_Standard_ADAURA":
            hr = 1.0
            hr_ci = [1.0, 1.0]
            p_val = 1.0
        else:
            rate_exp = n_events / float(np.sum(times))
            hr = rate_exp / rate_soc if rate_soc > 0.0 else float("inf")
            se = math.sqrt(1.0 / max(1, n_events) + 1.0 / max(1, soc_event_count))
            log_hr = math.log(max(1e-6, hr))
            hr_ci = [math.exp(log_hr - 1.96 * se), math.exp(log_hr + 1.96 * se)]
            _, p_val = logrank_test(times, events, soc_times, soc_events)

        summary_rows.append(
            {
                "protocol": pk,
                "name": PROTOCOLS[pk]["name"],
                "dfs_overall_5yr": round(dfs_overall, 2),
                "dfs_tier1_5yr": round(dfs_t1, 2),
                "dfs_tier3_5yr": round(dfs_t3, 2),
                "events": n_events,
                "median_tier3_relapse_months": median_t3_relapse_months,
                "hr_vs_soc": round(hr, 4),
                "hr_ci": [round(hr_ci[0], 4), round(hr_ci[1], 4)],
                "p_value": p_val,
                "dose_pct": round(mean_dose, 2),
            }
        )

    print("\n" + "=" * 118)
    print(
        f"{'PROTOCOL / TREATMENT ARM':<42} | {'5-YR DFS':<9} | {'TIER 1':<7} | {'TIER 3':<7} | "
        f"{'HR vs SOC':<17} | {'p-value':<10} | {'DOSE (TOX)'}"
    )
    print("=" * 118)
    for r in summary_rows:
        hr_str = (
            f"{r['hr_vs_soc']:.2f} [{r['hr_ci'][0]:.2f}-{r['hr_ci'][1]:.2f}]"
            if r["protocol"] != "Arm1_Standard_ADAURA"
            else "1.00 (REF)"
        )
        if r["protocol"] == "Arm1_Standard_ADAURA":
            p_str = "Reference"
        elif r["p_value"] < 0.001:
            p_str = f"{r['p_value']:.2e}"
        else:
            p_str = f"{r['p_value']:.4f}"
        print(
            f"{r['name'][:42]:<42} | {r['dfs_overall_5yr']:>6.1f} % | "
            f"{r['dfs_tier1_5yr']:>5.1f}% | {r['dfs_tier3_5yr']:>5.1f}% | "
            f"{hr_str:<17} | {p_str:<10} | {r['dose_pct']:>5.1f} %"
        )
    print("=" * 118)

    out_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "fast_superiority_benchmark_results.json"
    )
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(summary_rows, f, indent=2)
        f.write("\n")

    print(f"\n✓ Saved Benchmark Summary JSON: {out_path}\n")


if __name__ == "__main__":
    main()
