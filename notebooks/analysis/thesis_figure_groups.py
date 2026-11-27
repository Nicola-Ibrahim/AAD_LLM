"""Specifications for the thesis comparisons over saved benchmark data."""

from dataclasses import dataclass
from typing import Literal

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
    """Return the requested comparisons and appendix pages in thesis order."""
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
