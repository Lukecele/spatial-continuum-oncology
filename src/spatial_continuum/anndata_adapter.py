"""
scverse AnnData Interoperability Adapter for spatial-continuum.
Provides bidirectional conversion and direct annotation of scverse AnnData objects
with reaction-diffusion biophysical parameters, spatial sanctuary metrics,
and Composite Resistance Index (CRI) clinical stratification tiers.

Design Philosophy:
- Zero-impact on base package: pure standard library remains default.
- If 'anndata', 'pandas', or 'numpy' are absent, informative ImportError is raised on use.
- Conforms fully to scverse ecosystem guidelines:
  * Cell/sample clinical annotations and risk tiers stored in adata.obs
  * Quantitative CRI component scores mapped to adata.X (or var)
  * Spatial 2D coordinates automatically recognized and mapped to adata.obsm['spatial']
  * Exact Bessel transport parameters and scientific DOI anchors stored in adata.uns['spatial_continuum']
"""

import os
import csv
import math
import statistics
from typing import Any, Dict, List, Optional, Tuple, Union

from .cri_calc import bessel_k0_approx, calculate_cri

# Biophysical constants derived from Bessel reaction-diffusion transport modeling
# (Celebrano et al., Open Computational Suite DOI: 10.5281/zenodo.23623653)
BESSEL_TRANSPORT_METRICS = {
    "r0_vessel_radius_um": 8.0,
    "rcrit_effective_penetration_um": 42.1,
    "delta_r_sanctuary_thickness_um": 34.1,
    "mean_penetration_depth_lambda_um": 25.5,
    "free_diffusion_coefficient_cm2_s": 1.2e-6,
    "effective_diffusivity_cm2_s": 1.5e-7,
    "interstitial_elimination_rate_s_inv": 2.3e-4,
    "model_equation": "C(r) = C0 * [K0(r/lambda) * I0(R/lambda) - I0(r/lambda) * K0(R/lambda)] / [K0(r0/lambda) * I0(R/lambda) - I0(r0/lambda) * K0(R/lambda)]",
}

SCIENTIFIC_ANCHORS = {
    "framework": "Spatial-Genomic Oncology Continuum",
    "primary_doi": "10.5281/zenodo.23623653",
    "primary_doi_url": "https://doi.org/10.5281/zenodo.23623653",
    "zenodo_monograph_doi": "10.5281/zenodo.23754999",
    "repository": "https://github.com/Lukecele/spatial-continuum-oncology",
    "documentation": "https://lukecele.github.io/spatial-continuum-oncology/",
    "weights": {"w_spatial": 0.47, "w_genomic": 0.33, "w_stroma": 0.20},
    "clinical_protocol": "Post-ADAURA Osimertinib Cessation vs Consolidation Protocol",
}


def _is_anndata_like(obj: Any) -> bool:
    """Return True if obj satisfies the scverse AnnData protocol (.obs, .uns, .obsm, .X)."""
    return (
        hasattr(obj, "obs")
        and hasattr(obj, "uns")
        and hasattr(obj, "obsm")
        and hasattr(obj, "X")
    )


def _obs_columns(obs: Any) -> List[str]:
    if hasattr(obs, "columns"):
        return list(obs.columns)
    if isinstance(obs, dict):
        return list(obs.keys())
    raise TypeError(f"Unsupported .obs container type: {type(obs)}")


def _iter_obs_rows(obs: Any):
    """Yield row mappings for either a pandas DataFrame or a pure-Python table/dict-of-lists."""
    if hasattr(obs, "iterrows"):
        for _, row in obs.iterrows():
            yield row
        return
    if isinstance(obs, dict):
        cols = list(obs.keys())
        n = len(obs[cols[0]]) if cols else 0
        for i in range(n):
            yield {c: obs[c][i] for c in cols}
        return
    raise TypeError(f"Unsupported .obs container type: {type(obs)}")


def _obs_length(target: Any) -> int:
    if hasattr(target, "n_obs"):
        return int(target.n_obs)
    if hasattr(target.obs, "__len__"):
        if isinstance(target.obs, dict):
            first = next(iter(target.obs.values()), [])
            return len(first)
        return len(target.obs)
    raise TypeError("Cannot determine observation count from AnnData-like object")


def _extract_1d_values(col: Any) -> List[float]:
    if hasattr(col, "toarray"):
        col = col.toarray()
    if hasattr(col, "tolist"):
        vals = col.tolist()
        if vals and isinstance(vals[0], list):
            return [float(row[0]) for row in vals]
        return [float(v) for v in vals]
    return [float(v) for v in col]


def _extract_bool_values(col: Any) -> List[bool]:
    if hasattr(col, "tolist"):
        return [bool(v) for v in col.tolist()]
    return [bool(v) for v in col]


def _extract_2d_coords(coords_obj: Any) -> List[Tuple[float, float]]:
    if hasattr(coords_obj, "tolist"):
        raw = coords_obj.tolist()
    else:
        raw = list(coords_obj)
    return [(float(pt[0]), float(pt[1])) for pt in raw]


def _try_import_numpy_and_scipy():
    """Return (np, cKDTree, k0) if numpy+scipy are installed, else (None, None, None)."""
    try:
        import numpy as np
        from scipy.spatial import cKDTree
        from scipy.special import k0
        return np, cKDTree, k0
    except ImportError:
        return None, None, None


def _check_dependencies():
    """Verify that anndata, pandas, and numpy are available."""
    try:
        import anndata
        import pandas
        import numpy
        return anndata, pandas, numpy
    except ImportError as e:
        raise ImportError(
            "scverse AnnData interoperability requires 'anndata' and 'pandas'. "
            "Please install them via: pip install anndata pandas"
        ) from e


def to_anndata(
    data: Union[str, os.PathLike, List[Dict[str, Any]], Any],
    pattern_col: str = "histology_pattern",
    tp53_col: str = "tp53_status",
    rb1_col: str = "rb1_status",
    stroma_col: str = "stromal_grade",
    patient_id_col: Optional[str] = None,
    spatial_cols: Tuple[str, str] = ("spatial_x", "spatial_y"),
) -> Any:
    """
    Convert a clinical cohort (file path, DataFrame, or list of dicts) into an scverse AnnData object.

    Calculates CRI metrics for every record and populates:
      - adata.obs: all input annotations + S_score, G_score, M_score, CRI_Score, Risk_Tier, Expected_5yr_DFS, Clinical_Action
      - adata.X: 2D matrix of shape (n_obs, 4) with [S, G, M, CRI]
      - adata.var_names: ['spatial_decoupling_score', 'genomic_risk_score', 'stromal_barrier_score', 'composite_resistance_index']
      - adata.obsm['spatial']: 2D coordinates if spatial_cols or standard aliases (x/y) exist
      - adata.uns['spatial_continuum']: biophysical transport constants and publication metadata

    Parameters:
      data: File path (TSV/CSV), pandas DataFrame, or list of record dicts.
      pattern_col: Name or alias of the histology pattern column.
      tp53_col: Name or alias of the TP53 mutation status column.
      rb1_col: Name or alias of the RB1 mutation status column.
      stroma_col: Name or alias of the stromal desmoplasia / CAF grade column.
      patient_id_col: Column to use for observation index (default: auto-detected or numeric).
      spatial_cols: Tuple of column names for 2D spatial coordinates (e.g. ('spatial_x', 'spatial_y')).

    Returns:
      anndata.AnnData: Annotated data object conforming to scverse ecosystem standards.
    """
    anndata, pd, np = _check_dependencies()

    # 1. Parse input to pandas DataFrame
    if isinstance(data, (str, os.PathLike)):
        filepath = str(data)
        if not os.path.exists(filepath):
            raise FileNotFoundError(f"Cohort data file not found: {filepath}")
        delimiter = "\t" if filepath.endswith(".tsv") else ","
        df = pd.read_csv(filepath, sep=delimiter)
    elif isinstance(data, pd.DataFrame):
        df = data.copy()
    elif isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
        df = pd.DataFrame(data)
    else:
        raise TypeError(
            f"Unsupported data type for to_anndata: {type(data)}. Expected path string, pandas DataFrame, or list of dicts."
        )

    # 2. Identify column mappings with case-insensitive and alias fallbacks
    col_map = {col.lower().strip(): col for col in df.columns}

    def _resolve_col(preferred: str, aliases: List[str]) -> Optional[str]:
        p = preferred.lower().strip()
        if p in col_map:
            return col_map[p]
        for a in aliases:
            al = a.lower().strip()
            if al in col_map:
                return col_map[al]
            # Partial substring match
            for col_lower, orig in col_map.items():
                if al in col_lower:
                    return orig
        return None

    resolved_pattern = _resolve_col(pattern_col, ["pattern", "histology", "architecture", "morphology"])
    resolved_tp53 = _resolve_col(tp53_col, ["tp53", "p53", "tp53_mut", "tp53_status"])
    resolved_rb1 = _resolve_col(rb1_col, ["rb1", "rb", "rb1_mut", "rb1_status"])
    resolved_stroma = _resolve_col(stroma_col, ["stroma", "desmoplasia", "caf", "fibrosis", "stromal_grade"])

    # 3. Compute CRI for every row
    s_scores = []
    desc_s_list = []
    g_scores = []
    desc_g_list = []
    m_scores = []
    desc_m_list = []
    cri_scores = []
    tiers = []
    pfs_list = []
    actions = []
    action_shorts = []

    for _, row in df.iterrows():
        p_val = row[resolved_pattern] if resolved_pattern else ""
        t_val = row[resolved_tp53] if resolved_tp53 else "wt"
        r_val = row[resolved_rb1] if resolved_rb1 else "wt"
        m_val = row[resolved_stroma] if resolved_stroma else "moderate"

        res = calculate_cri(p_val, tp53=t_val, rb1=r_val, stroma=m_val)
        s_scores.append(res["S"])
        desc_s_list.append(res["desc_S"])
        g_scores.append(res["G"])
        desc_g_list.append(res["desc_G"])
        m_scores.append(res["M"])
        desc_m_list.append(res["desc_M"])
        cri_scores.append(res["CRI"])
        tiers.append(res["tier"])
        pfs_list.append(res["pfs_5yr"])
        actions.append(res["action"])
        action_shorts.append(res["action_short"])

    # Populate calculated columns in DataFrame
    df["S_score"] = s_scores
    df["desc_S"] = desc_s_list
    df["G_score"] = g_scores
    df["desc_G"] = desc_g_list
    df["M_score"] = m_scores
    df["desc_M"] = desc_m_list
    df["CRI_Score"] = cri_scores
    df["Risk_Tier"] = tiers
    df["Expected_5yr_DFS"] = pfs_list
    df["Clinical_Action"] = actions
    df["Action_Summary"] = action_shorts

    # 4. Resolve observation index
    resolved_id = None
    if patient_id_col and patient_id_col.lower().strip() in col_map:
        resolved_id = col_map[patient_id_col.lower().strip()]
    else:
        for candidate in ["patient_id", "sample_id", "id", "cell_id", "barcode", "patient"]:
            if candidate in col_map:
                resolved_id = col_map[candidate]
                break

    if resolved_id:
        df.index = df[resolved_id].astype(str)
    else:
        df.index = [f"sample_{i+1:04d}" for i in range(len(df))]

    # 5. Extract Feature Matrix X
    feature_matrix = np.column_stack([s_scores, g_scores, m_scores, cri_scores]).astype(np.float32)
    var_names = [
        "spatial_decoupling_score",
        "genomic_risk_score",
        "stromal_barrier_score",
        "composite_resistance_index",
    ]
    var_df = pd.DataFrame(
        {
            "feature_name": var_names,
            "weight": [0.47, 0.33, 0.20, 1.00],
            "description": [
                "Bessel-derived spatial vascular decoupling distance score (S)",
                "Co-mutational clonal plasticity score (G)",
                "Stromal desmoplasia and interstitial fluid pressure score (M)",
                "Composite Resistance Index weighted sum (CRI)",
            ],
        },
        index=var_names,
    )

    # 6. Check for spatial 2D coordinates
    obsm_dict = {}
    x_col = _resolve_col(spatial_cols[0], ["spatial_x", "coord_x", "x", "pos_x", "image_x"])
    y_col = _resolve_col(spatial_cols[1], ["spatial_y", "coord_y", "y", "pos_y", "image_y"])

    if x_col and y_col and x_col != y_col:
        try:
            x_vals = pd.to_numeric(df[x_col], errors="coerce").fillna(0.0).values
            y_vals = pd.to_numeric(df[y_col], errors="coerce").fillna(0.0).values
            obsm_dict["spatial"] = np.column_stack([x_vals, y_vals]).astype(np.float64)
        except Exception:
            pass

    # 7. Construct AnnData
    adata = anndata.AnnData(
        X=feature_matrix,
        obs=df,
        var=var_df,
        obsm=obsm_dict if obsm_dict else None,
    )

    # 8. Set unstructured metadata uns
    adata.uns["spatial_continuum"] = {
        **SCIENTIFIC_ANCHORS,
        "bessel_transport_metrics": BESSEL_TRANSPORT_METRICS,
        "anndata_adapter_version": "1.0.5",
    }

    return adata


def annotate_anndata(
    adata: Any,
    pattern_key: str = "histology_pattern",
    tp53_key: str = "tp53_status",
    rb1_key: str = "rb1_status",
    stroma_key: str = "stromal_grade",
    copy: bool = False,
) -> Any:
    """
    Annotate an existing scverse AnnData object in-place (or on a copy) with CRI scores.

    Takes cell/spot/patient observations in adata.obs, computes CRI resistance tiers,
    adds CRI columns to adata.obs, and records biophysical transport constants in adata.uns.

    Parameters:
      adata: An existing anndata.AnnData instance.
      pattern_key: Column key in adata.obs for histology pattern.
      tp53_key: Column key in adata.obs for TP53 status.
      rb1_key: Column key in adata.obs for RB1 status.
      stroma_key: Column key in adata.obs for stromal desmoplasia.
      copy: If True, operates on and returns a copy; otherwise modifies in-place.

    Returns:
      anndata.AnnData: Annotated AnnData instance.
    """
    if not _is_anndata_like(adata):
        raise TypeError(f"Expected anndata.AnnData (or AnnData-compatible) instance, got {type(adata)}")

    target = adata.copy() if copy else adata

    obs_cols = {col.lower().strip(): col for col in _obs_columns(target.obs)}

    def _resolve(key: str, aliases: List[str]) -> Optional[str]:
        k = key.lower().strip()
        if k in obs_cols:
            return obs_cols[k]
        for a in aliases:
            al = a.lower().strip()
            if al in obs_cols:
                return obs_cols[al]
            for c_lower, orig in obs_cols.items():
                if al in c_lower:
                    return orig
        return None

    resolved_pattern = _resolve(pattern_key, ["pattern", "histology", "architecture"])
    resolved_tp53 = _resolve(tp53_key, ["tp53", "p53", "tp53_mut"])
    resolved_rb1 = _resolve(rb1_key, ["rb1", "rb", "rb1_mut"])
    resolved_stroma = _resolve(stroma_key, ["stroma", "desmoplasia", "caf", "fibrosis"])

    s_scores = []
    desc_s_list = []
    g_scores = []
    desc_g_list = []
    m_scores = []
    desc_m_list = []
    cri_scores = []
    tiers = []
    pfs_list = []
    actions = []
    action_shorts = []

    for row in _iter_obs_rows(target.obs):
        p_val = row[resolved_pattern] if resolved_pattern else ""
        t_val = row[resolved_tp53] if resolved_tp53 else "wt"
        r_val = row[resolved_rb1] if resolved_rb1 else "wt"
        m_val = row[resolved_stroma] if resolved_stroma else "moderate"

        res = calculate_cri(p_val, tp53=t_val, rb1=r_val, stroma=m_val)
        s_scores.append(res["S"])
        desc_s_list.append(res["desc_S"])
        g_scores.append(res["G"])
        desc_g_list.append(res["desc_G"])
        m_scores.append(res["M"])
        desc_m_list.append(res["desc_M"])
        cri_scores.append(res["CRI"])
        tiers.append(res["tier"])
        pfs_list.append(res["pfs_5yr"])
        actions.append(res["action"])
        action_shorts.append(res["action_short"])

    target.obs["S_score"] = s_scores
    target.obs["desc_S"] = desc_s_list
    target.obs["G_score"] = g_scores
    target.obs["desc_G"] = desc_g_list
    target.obs["M_score"] = m_scores
    target.obs["desc_M"] = desc_m_list
    target.obs["CRI_Score"] = cri_scores
    target.obs["Risk_Tier"] = tiers
    target.obs["Expected_5yr_DFS"] = pfs_list
    target.obs["Clinical_Action"] = actions
    target.obs["Action_Summary"] = action_shorts

    if "spatial_continuum" not in target.uns:
        target.uns["spatial_continuum"] = {}

    target.uns["spatial_continuum"].update({
        **SCIENTIFIC_ANCHORS,
        "bessel_transport_metrics": BESSEL_TRANSPORT_METRICS,
        "anndata_adapter_version": "1.0.7",
    })

    return target


def from_anndata(
    adata: Any,
    to_dataframe: bool = True,
) -> Union[Any, List[Dict[str, Any]]]:
    """
    Extract annotated clinical observations and CRI resistance metrics from an scverse AnnData object.

    Parameters:
      adata: An anndata.AnnData (or AnnData-compatible) instance containing spatial_continuum annotations.
      to_dataframe: If True, returns a copy of adata.obs (DataFrame/table); otherwise returns a list of dicts.

    Returns:
      pandas.DataFrame (or table) or List[Dict[str, Any]]: The extracted table of observations.
    """
    if not _is_anndata_like(adata):
        raise TypeError(f"Expected anndata.AnnData (or AnnData-compatible) instance, got {type(adata)}")

    obs_copy = adata.obs.copy() if hasattr(adata.obs, "copy") else dict(adata.obs)

    # Append spatial coordinates if present in obsm
    if "spatial" in adata.obsm and adata.obsm["spatial"] is not None:
        coords = adata.obsm["spatial"]
        if hasattr(coords, "shape") and len(coords.shape) >= 2 and coords.shape[1] >= 2:
            obs_copy["spatial_x"] = coords[:, 0]
            obs_copy["spatial_y"] = coords[:, 1]
        elif isinstance(coords, (list, tuple)) and len(coords) > 0 and len(coords[0]) >= 2:
            obs_copy["spatial_x"] = [float(pt[0]) for pt in coords]
            obs_copy["spatial_y"] = [float(pt[1]) for pt in coords]

    if to_dataframe:
        return obs_copy
    if hasattr(obs_copy, "to_dict"):
        return obs_copy.to_dict(orient="records")
    return [dict(row) for row in _iter_obs_rows(obs_copy)]


def _check_scipy():
    """Verify that scipy is available for spatial and Bessel computations."""
    try:
        from scipy.spatial import cKDTree
        from scipy.special import k0
        return cKDTree, k0
    except ImportError as e:
        raise ImportError(
            "Spatial sanctuary and distance computations require 'scipy'. "
            "Please install it via: pip install scipy"
        ) from e


def compute_spatial_bessel_sanctuary(
    adata: Any,
    spatial_key: str = "spatial",
    vessel_mask: Optional[Any] = None,
    vessel_gene: str = "PECAM1",
    tumor_mask: Optional[Any] = None,
    tumor_gene: str = "EPCAM",
    vessel_threshold: float = 1.0,
    tumor_threshold: float = 1.0,
    spot_pitch_um: float = 2.0,
    lambda_um: float = 25.5,
    r0_um: float = 8.0,
    rcrit_um: float = 165.9,
    copy: bool = False,
) -> Any:
    """
    Compute biophysical Bessel reaction-diffusion drug penetration and identify
    perivascular pharmacological sanctuary zones in spatial transcriptomics / Visium HD data.

    Maps physical distances from functional microvessels (CD31+/PECAM1+) using KD-Tree,
    solves the cylindrical Bessel K0 transport equation C(r)/C0, and annotates:
      - adata.obs['distance_to_nearest_capillary_um']: Euclidean distance in micrometers
      - adata.obs['bessel_drug_concentration_ratio']: C(r)/C0 normalized concentration (0.0 to 1.0)
      - adata.obs['sanctuary_class']: 'Capillary', 'Effective Penetration (<100 um)',
                                    'Attenuated Zone (100-166 um)', 'Pharmacological Sanctuary (>166 um)'
      - adata.obs['is_sanctuary_spot']: Boolean flag for spots in pharmacological sanctuary (> rcrit_um)
      - adata.uns['spatial_bessel_sanctuary']: Summary dictionary with tissue sanctuary burden statistics.

    Parameters:
      adata: anndata.AnnData instance with spatial coordinates.
      spatial_key: Key in adata.obsm storing (x, y) coordinates (default: 'spatial').
      vessel_mask: Optional boolean array identifying endothelial/capillary spots.
      vessel_gene: Gene name to identify vessels if vessel_mask is None (default: 'PECAM1').
      tumor_mask: Optional boolean array identifying tumor spots.
      tumor_gene: Gene name to identify tumor spots if tumor_mask is None (default: 'EPCAM').
      vessel_threshold: Expression cutoff for vessel detection (default: 1.0).
      tumor_threshold: Expression cutoff for tumor detection (default: 1.0).
      spot_pitch_um: Conversion factor from coordinate units to micrometers (default: 2.0 um).
      lambda_um: Biophysical mean penetration depth lambda in micrometers (default: 25.5 um).
      r0_um: Capillary radius in micrometers (default: 8.0 um).
      rcrit_um: Critical therapeutic penetration cutoff in micrometers (default: 165.9 um).
      copy: If True, returns a copy of adata; otherwise annotates in place.

    Returns:
      anndata.AnnData: Annotated spatial AnnData object.
    """
    if not _is_anndata_like(adata):
        raise TypeError(f"Expected anndata.AnnData (or AnnData-compatible) instance, got {type(adata)}")

    target = adata.copy() if copy else adata
    n_obs = _obs_length(target)
    np, cKDTree, k0_scipy = _try_import_numpy_and_scipy()
    obs_cols = _obs_columns(target.obs)

    # 1. Resolve 2D spatial coordinates
    coords_py: List[Tuple[float, float]]
    if spatial_key in target.obsm and target.obsm[spatial_key] is not None:
        raw_coords = target.obsm[spatial_key]
        if hasattr(raw_coords, "shape") and len(raw_coords.shape) >= 2 and raw_coords.shape[1] >= 2:
            coords_py = _extract_2d_coords(raw_coords[:, :2])
        elif isinstance(raw_coords, (list, tuple)) and len(raw_coords) == n_obs and len(raw_coords[0]) >= 2:
            coords_py = _extract_2d_coords(raw_coords)
        else:
            raise KeyError(f"Invalid coordinate matrix in target.obsm['{spatial_key}'].")
    elif "spatial_x" in obs_cols and "spatial_y" in obs_cols:
        xs = _extract_1d_values(target.obs["spatial_x"])
        ys = _extract_1d_values(target.obs["spatial_y"])
        coords_py = list(zip(xs, ys))
    elif "x" in obs_cols and "y" in obs_cols:
        xs = _extract_1d_values(target.obs["x"])
        ys = _extract_1d_values(target.obs["y"])
        coords_py = list(zip(xs, ys))
    else:
        raise KeyError(
            f"Spatial coordinates not found. Checked target.obsm['{spatial_key}'] "
            "and target.obs['spatial_x'/'spatial_y']."
        )

    # Helper to extract 1D gene expression values without requiring numpy/pandas
    def _get_expr(gene: str) -> Optional[List[float]]:
        var_names = getattr(target, "var_names", None)
        if var_names is not None and gene in var_names:
            if hasattr(var_names, "get_loc"):
                idx = var_names.get_loc(gene)
            else:
                idx = list(var_names).index(gene)
            X = target.X
            if hasattr(X, "shape"):
                return _extract_1d_values(X[:, idx])
            return [float(row[idx]) for row in X]
        if gene in obs_cols:
            return _extract_1d_values(target.obs[gene])
        for c in obs_cols:
            if c.lower() == gene.lower():
                return _extract_1d_values(target.obs[c])
        return None

    # 2. Resolve vessel mask
    if vessel_mask is not None:
        is_vessel = _extract_bool_values(vessel_mask)
    else:
        v_expr = _get_expr(vessel_gene)
        if v_expr is not None:
            is_vessel = [val > vessel_threshold for val in v_expr]
        elif "is_vessel" in obs_cols:
            is_vessel = _extract_bool_values(target.obs["is_vessel"])
        elif "is_endo" in obs_cols:
            is_vessel = _extract_bool_values(target.obs["is_endo"])
        else:
            raise ValueError(
                f"Cannot identify vessel spots: '{vessel_gene}' not found in var_names or obs."
            )

    n_vessels = sum(1 for v in is_vessel if v)
    if n_vessels == 0:
        raise ValueError("No vessel/capillary spots detected to compute diffusion distances.")

    # 3. Resolve tumor mask
    if tumor_mask is not None:
        t_raw = _extract_bool_values(tumor_mask)
        is_tumor = [t and (not v) for t, v in zip(t_raw, is_vessel)]
    else:
        t_expr = _get_expr(tumor_gene)
        if t_expr is not None:
            is_tumor = [(val > tumor_threshold) and (not v) for val, v in zip(t_expr, is_vessel)]
        elif "is_tumor" in obs_cols:
            t_raw = _extract_bool_values(target.obs["is_tumor"])
            is_tumor = [t and (not v) for t, v in zip(t_raw, is_vessel)]
        else:
            is_tumor = [not v for v in is_vessel]

    # 4. Nearest-capillary distance & Modified Bessel K0 drug concentration
    if np is not None and cKDTree is not None and k0_scipy is not None:
        coords_arr = np.asarray(coords_py, dtype=float)
        vessel_arr = np.asarray(is_vessel, dtype=bool)
        tree = cKDTree(coords_arr[vessel_arr])
        dists_raw, _ = tree.query(coords_arr)
        dists_um_arr = dists_raw * spot_pitch_um

        k0_r0 = float(k0_scipy(r0_um / lambda_um))
        bessel_arr = np.ones(n_obs, dtype=float)
        beyond_r0 = dists_um_arr > r0_um
        bessel_arr[beyond_r0] = k0_scipy(dists_um_arr[beyond_r0] / lambda_um) / k0_r0
        bessel_arr = np.clip(bessel_arr, 0.0, 1.0)

        dists_um_list = dists_um_arr.tolist()
        bessel_list = bessel_arr.tolist()
    else:
        vessel_coords = [coords_py[i] for i in range(n_obs) if is_vessel[i]]
        dists_um_list = []
        for x, y in coords_py:
            min_d = min(math.hypot(x - vx, y - vy) for vx, vy in vessel_coords)
            dists_um_list.append(min_d * spot_pitch_um)

        k0_r0 = bessel_k0_approx(r0_um / lambda_um)
        bessel_list = []
        for d in dists_um_list:
            if d <= r0_um:
                bessel_list.append(1.0)
            else:
                ratio = bessel_k0_approx(d / lambda_um) / k0_r0 if k0_r0 > 0 else 0.0
                bessel_list.append(max(0.0, min(1.0, ratio)))

    # 5. Spot-by-spot sanctuary classification
    classes: List[str] = []
    is_sanctuary: List[bool] = [False] * n_obs

    for i in range(n_obs):
        if is_vessel[i]:
            classes.append("Capillary (Endothelial)")
        elif is_tumor[i]:
            d = dists_um_list[i]
            if d <= 100.0:
                classes.append("Effective Penetration (<100 um)")
            elif d <= rcrit_um:
                classes.append("Attenuated Zone (100-166 um)")
            else:
                classes.append("Pharmacological Sanctuary (>166 um)")
                is_sanctuary[i] = True
        else:
            classes.append("Stroma / Normal Parenchyma")

    # 6. Write to obs
    target.obs["distance_to_nearest_capillary_um"] = (
        np.asarray(dists_um_list, dtype=float) if np is not None else dists_um_list
    )
    target.obs["bessel_drug_concentration_ratio"] = (
        np.asarray(bessel_list, dtype=float) if np is not None else bessel_list
    )
    target.obs["sanctuary_class"] = classes
    target.obs["is_sanctuary_spot"] = (
        np.asarray(is_sanctuary, dtype=bool) if np is not None else is_sanctuary
    )

    # 7. Compute tissue-level sanctuary burden
    n_tumor = sum(1 for t in is_tumor if t)
    n_sanctuary = sum(1 for s in is_sanctuary if s)
    sanctuary_fraction = round((n_sanctuary / max(n_tumor, 1)) * 100.0, 2)

    tumor_dists = [dists_um_list[i] for i in range(n_obs) if is_tumor[i]]
    if not tumor_dists:
        tumor_dists = [0.0]

    mean_dist = sum(tumor_dists) / float(len(tumor_dists))
    median_dist = float(statistics.median(tumor_dists))

    if "spatial_continuum" not in target.uns:
        target.uns["spatial_continuum"] = {}

    target.uns["spatial_bessel_sanctuary"] = {
        "total_spots": n_obs,
        "vessel_spots": n_vessels,
        "tumor_spots": n_tumor,
        "sanctuary_spots": n_sanctuary,
        "sanctuary_fraction_pct": sanctuary_fraction,
        "mean_tumor_vessel_distance_um": round(mean_dist, 2),
        "median_tumor_vessel_distance_um": round(median_dist, 2),
        "lambda_penetration_depth_um": lambda_um,
        "r0_capillary_radius_um": r0_um,
        "rcrit_sanctuary_threshold_um": rcrit_um,
        "spot_pitch_um": spot_pitch_um,
    }

    return target

