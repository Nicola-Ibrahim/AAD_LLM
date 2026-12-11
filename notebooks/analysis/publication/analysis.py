"""Numerical preparation shared by publication figures and curve artifacts."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from benchmark.domain.services.ecdf import EcdfConvergenceEngine
from benchmark.domain.vos import BenchmarkCondition, BenchmarkDataset, RunTrace
from shared.domain.bbob import BBOBFunction

DEFAULT_BUDGET = 100_000
GRID_POINTS = 300
TARGET_RULE = (
    "For each function, pool traces from all selected solvers and panels of the comparison. "
    "Count each source trial identity only once in the target pool. Use the existing 51-target "
    "adaptive rule on this pool. Use the noisy rule whenever any selected panel has positive "
    "noise, including mixed clean/noisy comparisons. For the lower bound, use the minimum "
    "per-trial positive gap floored at 1e-8 (clean) or the fifth percentile of per-trial minima "
    "floored at 1e-3 (noisy). The upper bound is the median of first positive gaps constrained "
    "to [1e2, 1e4]. Use logarithmic spacing and the engine's existing default bounds when there "
    "are no eligible positive gaps or the computed bounds are degenerate. Share the resulting "
    "exact array across all curves for that function."
)
CONVERGENCE_RULE = (
    "At each point on a 300-point logarithmic evaluation grid, report median and interquartile "
    "range of the best recorded clean gap so far. Carry recorded incumbents forward as in the "
    "existing analysis. Missing incumbents before the first measurement do not create "
    "observations. Nonfinite summaries are omitted from the log plot; finite gaps below 1e-12, "
    "including zero, use 1e-12 only for display."
)
OBSERVATION_RULE = (
    "Target attainment uses clean gaps at recorded IOH trace observations. It does not "
    "replay every objective query or use the separate noisy observation samples. At each "
    "grid point, the engine takes the minimum recorded gap through that point. Before "
    "the first observation the incumbent is +Infinity. The last recorded incumbent "
    "carries forward after the trace ends, including for timeouts and terminal failures. "
    "Executed trials that failed before recording any observations stay in the denominator "
    "with +Infinity throughout. Terminal failures with observations retain those observations. "
    "Missing required traces fail export unless they represent documented zero-evaluation "
    "failures. Unexecuted trials do not fill the required schedule."
)


@dataclass(frozen=True, slots=True)
class PublicationPanel:
    """One function and benchmark condition, with validated trials by display label."""

    problem_id: int
    label: str
    curves: Mapping[str, Sequence[RunTrace]]
    noise_std: float = 0.0
    trial_sources: Mapping[str, tuple[str, Sequence[tuple[int, int]]]] = field(default_factory=dict)
    panel_title: str | None = None

    @property
    def title(self) -> str:
        if self.panel_title:
            return self.panel_title
        name = BBOBFunction.get_name(self.problem_id)
        landscape = BBOBFunction.get_class(self.problem_id)
        detail = f"{landscape} · {self.label}" if self.label else landscape
        return f"f{self.problem_id} · {name}<br><sup>{detail}</sup>"


def _panel_key(panel: PublicationPanel) -> tuple:
    """Stable selection key for prepared results, independent of Python object identity."""
    sources = tuple(
        sorted(
            (solver, source, tuple(schedule))
            for solver, (source, schedule) in panel.trial_sources.items()
        )
    )
    return panel.problem_id, panel.label, panel.noise_std, tuple(sorted(panel.curves)), sources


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
    _curves: Mapping[tuple[tuple, str], CurveStatistics] = field(repr=False)

    def statistics_for(self, panel: PublicationPanel, solver: str) -> CurveStatistics:
        """Return prepared statistics for a selected panel series."""
        return self._curves[_panel_key(panel), solver]


class PublicationAnalysis:
    """Own publication grids, shared adaptive targets, and curve aggregation."""

    def __init__(self, budget: int = DEFAULT_BUDGET) -> None:
        self.budget = budget
        self.grid = np.geomspace(1, budget, GRID_POINTS)
        self._engine = EcdfConvergenceEngine()
        self._statistics_cache: dict[
            tuple[int, tuple[float, ...]], tuple[Sequence[RunTrace], CurveStatistics]
        ] = {}

    def resolve_targets(
        self,
        panels: Sequence[PublicationPanel],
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
            array = self.validate_targets(array, f"f{problem}")
            targets[problem] = array.tolist()
        return targets

    def prepare(
        self,
        panels: Sequence[PublicationPanel],
        supplied_targets: Mapping[int, Sequence[float]] | None = None,
        *,
        distinct_series: bool = False,
    ) -> PreparedPublication:
        """Resolve shared targets and calculate each unique selected run series once."""
        targets = self.resolve_targets(panels, supplied_targets, distinct_series=distinct_series)
        curves = {}
        for panel in panels:
            for solver, runs in panel.curves.items():
                curves[_panel_key(panel), solver] = self.compute_statistics(
                    runs, targets[panel.problem_id]
                )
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

    def aggregate_panels(
        self,
        panels: Mapping[str, Sequence[PublicationPanel]],
        prepared: PreparedPublication,
    ) -> dict[str, dict[str, np.ndarray]]:
        """Aggregate matched panel series, merging separate panels by function."""
        result = {}
        for title, group in panels.items():
            by_function: dict[int, dict[str, np.ndarray]] = defaultdict(dict)
            for panel in group:
                curves = by_function[panel.problem_id]
                for solver in panel.curves:
                    if solver in curves:
                        raise ValueError(
                            f"{title}: duplicate {solver} curve for f{panel.problem_id}"
                        )
                    curves[solver] = prepared.statistics_for(panel, solver).ecdf
            result[title] = self.aggregate_ecdf(by_function, tuple(by_function))
        return result

    @staticmethod
    def validate_targets(targets: Sequence[float], context: str) -> np.ndarray:
        """Validate and return one recorded or resolved positive target array."""
        array = np.asarray(targets, dtype=float)
        if array.ndim != 1 or not array.size or not np.all(np.isfinite(array) & (array > 0)):
            raise ValueError(f"{context} needs a finite, positive ECDF target array")
        return array
