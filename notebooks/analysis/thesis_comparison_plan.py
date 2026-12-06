"""Frozen thesis comparison scope; discovery only proposes future plan revisions."""

from dataclasses import replace

from notebooks.analysis.thesis_discovery import Discovery
from notebooks.analysis.thesis_figure_groups import (
    CORE_PROBLEMS,
    EXTENDED_PROBLEMS,
    FAMILIES,
    LUNA,
    QWEN3,
    QWEN14,
    QWEN32,
    STRATEGIES,
    FigureSpec,
    Mode,
    SeriesSpec,
)

PLAN_VERSION = "v2"
FAMILY_FOLDER = "08_function_families"
_MODELS = (
    ("qwen14", QWEN14, "Qwen2.5-Coder-14B"),
    ("qwen32", QWEN32, "Qwen2.5-Coder-32B"),
    ("qwen3", QWEN3, "Qwen3-Coder-Next"),
    ("luna", LUNA, "GPT-6 Luna"),
)
_LEGACY_TIMEOUT = "Historical execution timeout evidence for Qwen2.5-Coder-14B is incomplete."
_CONTROLLED_FUNCTIONS = (8, 15)
_LUNA_MATCHED_FUNCTIONS = (1, 8, 11)


def _references(dimension: int = 10, noise: float = 0.2) -> tuple[SeriesSpec, ...]:
    return tuple(
        SeriesSpec(label, None, None, strategy, dimension, noise)
        for label, strategy in (("CMA-ES", "cmaes"), ("DE", "de"), ("PSO", "pso"))
    )


def _model_series(entries: tuple[tuple[str, str], ...]) -> tuple[SeriesSpec, ...]:
    return tuple(SeriesSpec(label, model, "explicit", "baseline") for model, label in entries)


def _model_comparisons() -> tuple[FigureSpec, ...]:
    qwen = ((QWEN32, "Qwen2.5-Coder-32B"), (QWEN3, "Qwen3-Coder-Next"))
    cohorts = (
        ("matched_qwen", CORE_PROBLEMS, qwen, ""),
        ("matched_luna_qwen", _LUNA_MATCHED_FUNCTIONS, ((LUNA, "GPT-6 Luna"), *qwen), ""),
        ("qwen14_reference", CORE_PROBLEMS, ((QWEN14, "Qwen2.5-Coder-14B"),), _LEGACY_TIMEOUT),
    )
    specs = []
    for slug, problems, entries, limitation in cohorts:
        series = (*_model_series(entries), *_references())
        options = dict(
            descriptive=bool(limitation), strict_timeout=not limitation, limitation=limitation
        )
        specs.extend(
            (
                FigureSpec(
                    "01_overall_models",
                    slug,
                    "Equal-function aggregate over the declared shared function set.",
                    problems,
                    series,
                    kinds=("aggregate_ecdf",),
                    **options,
                ),
                FigureSpec(
                    "02_function_profiles",
                    slug,
                    "Function-specific convergence and ECDF profiles of the same cohort.",
                    problems,
                    series,
                    **options,
                ),
            )
        )
    return tuple(specs)


def _within_models() -> tuple[FigureSpec, ...]:
    specs = []
    for slug, model, name in _MODELS:
        strategies = ("baseline", "vectorization") if model == LUNA else STRATEGIES
        limitation = _LEGACY_TIMEOUT if model == QWEN14 else ""
        options = dict(
            descriptive=bool(limitation), strict_timeout=not limitation, limitation=limitation
        )
        specs.extend(
            (
                FigureSpec(
                    "03_prompt_strategies",
                    slug,
                    f"{name}: compare explicit prompt strategies at 10D and std 0.2.",
                    CORE_PROBLEMS,
                    tuple(SeriesSpec(s.title(), model, "explicit", s) for s in strategies)
                    + _references(),
                    **options,
                ),
                FigureSpec(
                    "04_environment_information",
                    slug,
                    f"{name}: compare Implicit and Explicit baseline at 10D and std 0.2.",
                    CORE_PROBLEMS,
                    (
                        SeriesSpec("Explicit", model, "explicit", "baseline"),
                        SeriesSpec("Implicit", model, "implicit", "baseline"),
                        *_references(),
                    ),
                    **options,
                ),
            )
        )
        if model == LUNA:
            # Keep the two historical timeout cohorts separate in these figures.
            specs[-2:] = [
                replace(spec, slug=f"{slug}_{seconds}s", problem_ids=problems)
                for spec in specs[-2:]
                for seconds, problems in ((60, _LUNA_MATCHED_FUNCTIONS), (30, (15, 21)))
            ]

        for problem in _CONTROLLED_FUNCTIONS:
            for folder, values, varying in (
                (
                    "05_noise_conditions",
                    (0.0, 0.2) if model == LUNA else (0.0, 0.05, 0.1, 0.2),
                    "noise",
                ),
                ("06_dimensionality", (10, 50) if model == LUNA else (2, 10, 50), "dimension"),
            ):
                conditions = [(10, v) if varying == "noise" else (int(v), 0.2) for v in values]
                series = tuple(
                    s
                    for dim, noise in conditions
                    for s in (
                        SeriesSpec(name, model, "explicit", "baseline", dim, noise),
                        *_references(dim, noise),
                    )
                )
                specs.append(
                    FigureSpec(
                        folder,
                        f"{slug}_f{problem:02d}",
                        f"{name}: compare {varying} conditions with references for each panel.",
                        (problem,),
                        series,
                        descriptive=True,
                        strict_timeout=False,
                        limitation=(
                            "Each condition uses a separately synthesized champion. "
                            "Recorded execution constraints may vary across conditions."
                            + (f" {limitation}" if limitation else "")
                        ),
                    )
                )
    return tuple(specs)


def _suite(mode: Mode) -> tuple[FigureSpec, ...]:
    series = (SeriesSpec("Qwen3-Coder-Next", QWEN3, mode, "baseline"), *_references())
    limitation = (
        "Implicit used a 60 s timeout on the five core functions and 30 s on the other 19. "
        "The aggregate is descriptive and does not establish a ranking against Explicit."
        if mode == "implicit"
        else ""
    )
    return tuple(
        FigureSpec(
            folder,
            f"qwen3_{mode}",
            purpose,
            EXTENDED_PROBLEMS,
            series,
            kinds=("aggregate_ecdf",),
            descriptive=bool(limitation),
            strict_timeout=not limitation,
            limitation=limitation,
        )
        for folder, purpose in (
            ("07_full_suite", f"{mode.title()} Qwen3 baseline across all 24 functions."),
            (FAMILY_FOLDER, f"{mode.title()} Qwen3 baseline by the five BBOB function families."),
        )
    )


def family_panels(spec: FigureSpec) -> dict[str, tuple[int, ...]] | None:
    """Identify the fixed aggregate panel definitions for family figures."""
    if spec.folder == FAMILY_FOLDER:
        return {label: problems for _, label, problems in FAMILIES}
    return None


def comparison_plan(discovery: Discovery | None = None) -> tuple[FigureSpec, ...]:
    """Return the declared figures and extend the Luna f8 profiles where validated."""
    specs = (*_model_comparisons(), *_within_models(), *_suite("explicit"), *_suite("implicit"))
    if discovery is not None:
        template = next(
            spec
            for spec in specs
            if spec.folder == "05_noise_conditions" and spec.slug == "luna_f08"
        )
        references = {
            (item.model, item.dimension, item.noise_std)
            for item in discovery.eligible
            if item.problem_id == 8 and item.is_reference
        }
        profiles = []
        for dim in (10, 50):
            for mode in ("explicit", "implicit"):
                levels = sorted(
                    {
                        item.noise_std
                        for item in discovery.eligible
                        if item.model == LUNA
                        and item.problem_id == 8
                        and item.dimension == dim
                        and item.mode == mode
                        and item.strategy == "baseline"
                    }
                )
                if len(levels) < 2:
                    continue
                series = tuple(
                    item
                    for noise in levels
                    for item in (
                        SeriesSpec("GPT-6 Luna", LUNA, mode, "baseline", dim, noise),
                        *(
                            ref
                            for ref in _references(dim, noise)
                            if (ref.strategy, dim, noise) in references
                        ),
                    )
                )
                profiles.append(
                    replace(
                        template,
                        slug=f"luna_f08_{dim}d_{mode}",
                        series=series,
                        purpose=f"GPT-6 Luna: {dim}D {mode.title()} baseline across validated noise levels.",
                    )
                )
        if profiles:
            specs = tuple(spec for spec in specs if spec is not template) + tuple(profiles)
    return tuple(sorted(specs, key=lambda spec: spec.folder))
