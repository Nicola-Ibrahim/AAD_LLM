"""Shared numerical preparation for publication plots and curve exports."""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from benchmark.domain.services.ecdf import EcdfConvergenceEngine
from benchmark.domain.vos import RunTrace


@dataclass(frozen=True, slots=True)
class CurveStatistics:
    """Calculated convergence summaries and target attainment for one solver series."""

    median: np.ndarray
    lower: np.ndarray
    upper: np.ndarray
    ecdf: np.ndarray


def prepare_curve_statistics(
    runs: Sequence[RunTrace], grid: np.ndarray, targets: np.ndarray
) -> CurveStatistics:
    """Calculate every curve statistic through the same benchmark-domain engine path."""
    with np.errstate(invalid="ignore"):
        median, lower, upper, ecdf = EcdfConvergenceEngine().compute_trajectory_and_ecdf(
            list(runs), grid, targets
        )
    return CurveStatistics(median, lower, upper, ecdf)
