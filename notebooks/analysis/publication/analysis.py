"""Numerical preparation shared by publication figures and curve artifacts."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from benchmark.domain.services.ecdf import EcdfConvergenceEngine
from benchmark.domain.vos import BenchmarkCondition, BenchmarkDataset, RunTrace


@dataclass(frozen=True, slots=True)
class CurveStatistics:
    """Calculated convergence summaries and target attainment for one solver series."""

    median: np.ndarray
    lower: np.ndarray
    upper: np.ndarray
    ecdf: np.ndarray


@dataclass(frozen=True, slots=True)
class PreparedPublication:
    """Shared targets, evaluation grid, and statistics for a group of selected panels."""

    grid: np.ndarray
    targets: dict[int, list[float]]
    curves: Mapping[tuple[int, int], CurveStatistics]


class PublicationAnalysis:
    """Own publication grids, shared adaptive targets, and curve aggregation."""

    def __init__(self, budget: int = 100_000) -> None:
        self.budget = budget
        self.grid = np.geomspace(1, budget, 300)
        self._engine = EcdfConvergenceEngine()
        self._statistics_cache: dict[
            tuple[int, tuple[float, ...]], tuple[Sequence[RunTrace], CurveStatistics]
        ] = {}

    def resolve_targets(
        self,
        panels: Sequence[object],
        supplied: Mapping[int, Sequence[float]] | None = None,
        *,
        distinct_series: bool = False,
    ) -> dict[int, list[float]]:
        """Resolve shared adaptive targets using the established trial pooling rule."""
        by_function = defaultdict(list)
        for panel in panels:
            if not panel.curves or any(not runs for runs in panel.curves.values()):
                raise ValueError(f"{panel.title} has a solver without trials")
            by_function[panel.problem_id].append(panel)
        targets = {}
        for problem, group in by_function.items():
            if supplied is not None:
                array = np.asarray(supplied[problem], dtype=float)
            else:
                noise = max(panel.noise_std for panel in group)
                condition = BenchmarkCondition(dim=1, noise_std=noise, problem_id=problem)
                dataset = BenchmarkDataset()
                seen = set()
                for panel in group:
                    for solver, runs in panel.curves.items():
                        source = panel.trial_sources.get(solver)
                        if source is not None and len(source[1]) != len(runs):
                            raise ValueError(
                                f"{panel.title}: trial identities do not match {solver}"
                            )
                        for index, run in enumerate(runs):
                            identity = (
                                (source[0], source[1][index])
                                if source is not None
                                else (id(runs), index)
                            )
                            if (source is not None or distinct_series) and identity in seen:
                                continue
                            seen.add(identity)
                            dataset.add_run(condition, solver, run)
                array = self._engine.compute_adaptive_targets(dataset, noise)
            if array.ndim != 1 or not array.size or not np.all(np.isfinite(array) & (array > 0)):
                raise ValueError(f"f{problem} needs a finite, positive ECDF target array")
            targets[problem] = array.tolist()
        return targets

    def prepare(
        self,
        panels: Sequence[object],
        supplied_targets: Mapping[int, Sequence[float]] | None = None,
        *,
        distinct_series: bool = False,
    ) -> PreparedPublication:
        """Resolve shared targets and calculate each unique selected run series once."""
        targets = self.resolve_targets(panels, supplied_targets, distinct_series=distinct_series)
        curves = {}
        for panel in panels:
            for runs in panel.curves.values():
                key = (panel.problem_id, id(runs))
                if key not in curves:
                    curves[key] = self.compute_statistics(runs, targets[panel.problem_id])
        return PreparedPublication(self.grid, targets, curves)

    def compute_statistics(
        self, runs: Sequence[RunTrace], targets: Sequence[float]
    ) -> CurveStatistics:
        """Calculate convergence summaries and target attainment with the domain engine."""
        key = (id(runs), tuple(float(target) for target in targets))
        if key in self._statistics_cache:
            return self._statistics_cache[key][1]
        with np.errstate(invalid="ignore"):
            median, lower, upper, ecdf = self._engine.compute_trajectory_and_ecdf(
                list(runs), self.grid, np.asarray(targets, dtype=float)
            )
        result = CurveStatistics(median, lower, upper, ecdf)
        self._statistics_cache[key] = (runs, result)
        return result

    def aggregate_ecdf(
        self,
        curves: Mapping[int, Mapping[str, np.ndarray]],
        functions: Sequence[int],
    ) -> dict[str, np.ndarray]:
        """Average per-function ECDFs equally after validating matched coverage."""
        if not functions or len(functions) != len(set(functions)):
            raise ValueError("An aggregate ECDF needs unique, nonempty function selections")
        if any(function not in curves for function in functions):
            raise ValueError("An aggregate ECDF requests a function absent from the data")
        solvers = tuple(curves[functions[0]])
        if any(set(curves[function]) != set(solvers) for function in functions):
            raise ValueError(
                "An aggregate ECDF requires matching function coverage for all solvers"
            )
        return {
            solver: np.mean([curves[function][solver] for function in functions], axis=0)
            for solver in solvers
        }
