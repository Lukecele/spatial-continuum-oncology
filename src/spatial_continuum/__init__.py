"""
The Spatial-Genomic Oncology Continuum (spatial-continuum)
Universal biophysical reaction-diffusion transport framework and In Silico Composite Resistance Index (CRI) (RUO).
Native scverse AnnData interoperability for spatial biology and precision oncology.
"""

__version__ = "1.0.7"
__author__ = "Luca Celebrano"
__email__ = "luca.celebrano1@gmail.com"

from .config import (
    DEFAULT_CONFIG_PATH,
    default_config_path,
    load_config,
    parse_simple_yaml,
)
from .cri_calc import calculate_cri
from .audit import K0_integral, run_deep_audit
from .anndata_adapter import (
    to_anndata,
    annotate_anndata,
    from_anndata,
    compute_spatial_bessel_sanctuary,
    BESSEL_TRANSPORT_METRICS,
    SCIENTIFIC_ANCHORS,
)
from .pinn_surrogate import (
    PINNTrainingSummary,
    SanctuaryPINNSurrogate,
    bessel_k0,
    exact_radial_drug_profile,
    infer_penetration_length_mle,
)
from .multi_vessel_2d import (
    MultiVessel2DResult,
    SanctuaryPINNEnsemble,
    solve_2d_multivessel_sanctuary,
    solve_2d_multivessel_sanctuary_from_config,
)

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "default_config_path",
    "load_config",
    "parse_simple_yaml",
    "calculate_cri",
    "K0_integral",
    "run_deep_audit",
    "to_anndata",
    "annotate_anndata",
    "from_anndata",
    "compute_spatial_bessel_sanctuary",
    "BESSEL_TRANSPORT_METRICS",
    "SCIENTIFIC_ANCHORS",
    "MultiVessel2DResult",
    "PINNTrainingSummary",
    "SanctuaryPINNEnsemble",
    "SanctuaryPINNSurrogate",
    "bessel_k0",
    "exact_radial_drug_profile",
    "infer_penetration_length_mle",
    "solve_2d_multivessel_sanctuary",
    "solve_2d_multivessel_sanctuary_from_config",
    "__version__",
]
