"""Declare publication cohorts and derive the frozen comparison figure plan."""

from dataclasses import dataclass, replace
from typing import Literal

from notebooks.analysis.publication.data import Discovery

FigureKind = Literal["convergence", "ecdf", "aggregate_ecdf"]
Mode = Literal["explicit", "implicit"]

QWEN14 = "qwen2.5-coder-14b-instruct-q4_k_m.gguf"
QWEN32 = "qwen2.5-coder-32b-instruct-q4_k_m.gguf"
QWEN3 = "gwdg.qwen3-coder-next"
LUNA = "openai.gpt-6-luna"

CORE_PROBLEMS = (1, 8, 11, 15, 21)
EXTENDED_PROBLEMS = tuple(range(1, 25))
STRATEGIES = ("baseline", "thinking", "vectorization", "guided")
FAMILIES = (
    ("separable", "Separable functions", tuple(range(1, 6))),
    ("low_moderate_conditioning", "Low or moderately conditioned functions", tuple(range(6, 10))),
    ("high_ill_conditioning", "Highly ill-conditioned functions", tuple(range(10, 15))),
    (
        "multimodal_adequate_structure",
        "Multimodal functions with adequate global structure",
        tuple(range(15, 20)),
    ),
    (
        "multimodal_weak_structure",
        "Multimodal functions with weak global structure",
        tuple(range(20, 25)),
    ),
)


@dataclass(frozen=True, slots=True)
class SeriesSpec:
    """Select one generated or classical optimizer for a benchmark condition."""

    label: str
    model: str | None
    mode: Mode | None
    strategy: str
    dimension: int = 10
    noise_std: float = 0.2


@dataclass(frozen=True, slots=True)
class FigureSpec:
    """Select the same optimizer roles for every function in a figure set."""

    folder: str
    slug: str
    purpose: str
    problem_ids: tuple[int, ...]
    series: tuple[SeriesSpec, ...]
    kinds: tuple[FigureKind, ...] = ("convergence", "ecdf")
    descriptive: bool = False
    strict_timeout: bool = True
    limitation: str = ""


def _baselines(dimension: int = 10, noise_std: float = 0.2) -> tuple[SeriesSpec, ...]:
    return tuple(
        SeriesSpec(label, None, None, strategy, dimension, noise_std)
        for label, strategy in (("CMA-ES", "cmaes"), ("DE", "de"), ("PSO", "pso"))
    )


def _qwen3(
    label: str = "Qwen3-Coder-Next",
    mode: Mode = "explicit",
    strategy: str = "baseline",
    dimension: int = 10,
    noise_std: float = 0.2,
) -> SeriesSpec:
    return SeriesSpec(label, QWEN3, mode, strategy, dimension, noise_std)


def _extended(mode: Mode) -> tuple[FigureSpec, ...]:
    series = (_qwen3(mode=mode), *_baselines())
    implicit = mode == "implicit"
    limitation = (
        "Implicit benchmarks used 60 s on the original five functions and 30 s on the "
        "additional 19. This supplement supports no full-suite ranking against Explicit."
        if implicit
        else ""
    )
    folder = "06_extended_bbob"
    options = dict(descriptive=implicit, strict_timeout=not implicit, limitation=limitation)
    specs = [
        FigureSpec(
            folder,
            f"{mode}_all_functions",
            f"{mode.title()} synthesis across all 24 BBOB functions, with equal function weight.",
            EXTENDED_PROBLEMS,
            series,
            kinds=("aggregate_ecdf",),
            **options,
        )
    ]
    specs.extend(
        FigureSpec(
            folder,
            f"{mode}_{slug}",
            f"{mode.title()} synthesis. {label}, with equal function weight.",
            problems,
            series,
            kinds=("aggregate_ecdf",),
            **options,
        )
        for slug, label, problems in FAMILIES
    )
    specs.append(
        FigureSpec(
            folder,
            f"{mode}_selected_functions",
            f"{mode.title()} synthesis on selected functions outside the original experiment.",
            (3, 6, 10, 16, 24),
            series,
            **options,
        )
    )
    # Four pages keep labels readable while retaining every function for each mode.
    for start in range(1, 25, 6):
        end = start + 5
        specs.append(
            FigureSpec(
                "appendix",
                f"{mode}_f{start:02d}_f{end:02d}",
                f"{mode.title()} per-function profiles, f{start} through f{end}.",
                tuple(range(start, end + 1)),
                series,
                **options,
            )
        )
    return tuple(specs)


def figure_groups() -> tuple[FigureSpec, ...]:
    """Return the requested comparisons and appendix pages in publication order."""
    qwen32 = SeriesSpec("Qwen2.5-Coder-32B", QWEN32, "explicit", "baseline")
    qwen14 = SeriesSpec("Qwen2.5-Coder-14B", QWEN14, "explicit", "baseline")
    luna = SeriesSpec("GPT-6 Luna", LUNA, "explicit", "baseline")
    bases = _baselines()
    model_series = (qwen32, _qwen3(), *bases)
    noise_series = tuple(
        series
        for noise in (0.0, 0.05, 0.1, 0.2)
        for series in (_qwen3(noise_std=noise), *_baselines(noise_std=noise))
    )
    dimension_series = tuple(
        series
        for dimension in (2, 10, 50)
        for series in (_qwen3(dimension=dimension), *_baselines(dimension=dimension))
    )
    return (
        FigureSpec(
            "01_model_comparison",
            "matched_models",
            "Compare Qwen 32B and Qwen3 under matching benchmark conditions.",
            CORE_PROBLEMS,
            model_series,
        ),
        FigureSpec(
            "01_model_comparison",
            "descriptive_models",
            "Describe Qwen 14B alongside Qwen 32B and Qwen3.",
            CORE_PROBLEMS,
            (qwen14, *model_series),
            descriptive=True,
            strict_timeout=False,
            limitation="The historical execution timeout for Qwen 14B is unverified.",
        ),
        FigureSpec(
            "02_prompt_strategies",
            "qwen3_strategies",
            "Compare the four explicit Qwen3 prompt strategies.",
            CORE_PROBLEMS,
            tuple(_qwen3(strategy.title(), strategy=strategy) for strategy in STRATEGIES) + bases,
        ),
        FigureSpec(
            "03_environment_information",
            "qwen3_modes",
            "Compare implicit and explicit Qwen3 baseline champions on the original five functions.",
            CORE_PROBLEMS,
            (_qwen3("Explicit"), _qwen3("Implicit", mode="implicit"), *bases),
        ),
        FigureSpec(
            "04_noise_conditions",
            "qwen3_across_noise",
            "Compare separately synthesized Qwen3 champions and classical references across noise.",
            (8, 15),
            noise_series,
            descriptive=True,
            strict_timeout=False,
            limitation="Each noise condition has a separately synthesized champion.",
        ),
        FigureSpec(
            "05_dimensionality",
            "qwen3_across_dimensions",
            "Compare separately synthesized Qwen3 champions across dimensions at fixed budget.",
            (8, 15),
            dimension_series,
            descriptive=True,
            strict_timeout=False,
            limitation="Each dimension has a separately synthesized champion.",
        ),
        *_extended("explicit"),
        *_extended("implicit"),
        FigureSpec(
            "07_luna_comparison",
            "luna_and_qwen",
            "Compare Luna with Qwen3 and Qwen 32B on three protocol-matched functions.",
            (1, 8, 11),
            (luna, _qwen3(), qwen32, *bases),
        ),
    )


# Frozen comparison plan and optional discovery-driven extensions.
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
        series = (*_model_series(entries), *_baselines())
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
                    + _baselines(),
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
                        *_baselines(),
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
                        *_baselines(dim, noise),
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
    series = (SeriesSpec("Qwen3-Coder-Next", QWEN3, mode, "baseline"), *_baselines())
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
                            for ref in _baselines(dim, noise)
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
