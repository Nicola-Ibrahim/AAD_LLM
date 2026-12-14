"""Read and summarize saved LLaMEA generation histories for publication."""

import math
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from notebooks.analysis.publication.plan import CORE_MODELS, model_display_name

SYNTHESIS_MODELS = (*CORE_MODELS, "anthropic.claude-sonnet-5-5")
SYNTHESIS_FUNCTIONS = (1, 8, 11, 15, 21)
SYNTHESIS_DIMENSIONS = (10, 50)
SYNTHESIS_NOISES = (0.0, 0.2)
SYNTHESIS_MODES = ("explicit", "implicit")
SYNTHESIS_SCAFFOLDS = ("baseline", "vectorization")
SYNTHESIS_GENERATIONS = tuple(range(1, 11))
IMPROVEMENT_FLOOR = 1e-12

CANDIDATE_HISTORY_FIELDS = (
    "experiment_id",
    "model_id",
    "model",
    "problem_id",
    "dimension",
    "noise_coefficient",
    "noise_model",
    "information_mode",
    "scaffold",
    "experiment_status",
    "synthesis_seed",
    "evaluation_budget",
    "maximum_generations",
    "true_optimum",
    "iteration_id",
    "generation",
    "algorithm_name",
    "raw_fitness",
    "final_clean_optimality_gap",
    "relative_error",
    "evaluations_used",
    "runtime_seconds",
    "llm_generation_seconds",
    "timed_out",
    "converged",
    "code_path",
    "error_type",
    "error_message",
    "error_traceback",
    "candidate_succeeded",
    "is_matched_configuration",
    "reference_generation",
    "reference_clean_gap",
    "best_so_far_clean_gap",
    "improvement_ratio",
    "achieved_tenfold_improvement",
    "is_champion_generation",
)


def load_synthesis_history(root: Path) -> list[dict]:
    """Load scoped experiment and candidate rows in persisted generation order."""
    database = (root / "data" / "db.sqlite3").resolve()
    placeholders = ",".join("?" for _ in SYNTHESIS_MODELS)
    query = f"""
        WITH generations AS (
            SELECT iterations.*,
                   ROW_NUMBER() OVER (
                       PARTITION BY experiment_id ORDER BY id
                   ) AS generation
            FROM iterations
        )
        SELECT e.id AS experiment_id,
               e.llm_name AS model_id,
               e.problem_id,
               e.dim AS dimension,
               COALESCE(e.noise_std, 0.0) AS noise_coefficient,
               e.noise_model,
               e.mode AS information_mode,
               e.prompt_strategy AS scaffold,
               e.status AS experiment_status,
               e.synthesis_seed,
               e.budget AS evaluation_budget,
               e.max_iterations AS maximum_generations,
               e.true_optimum,
               i.id AS iteration_id,
               i.generation,
               i.algorithm_name,
               i.raw_fitness,
               i.final_error AS final_clean_optimality_gap,
               i.relative_error,
               i.evaluations_used,
               i.runtime_seconds,
               i.llm_generation_time AS llm_generation_seconds,
               i.timed_out,
               i.converged,
               i.code_path,
               (SELECT error_type FROM error_logs WHERE iteration_id=i.id ORDER BY id LIMIT 1)
                   AS error_type,
               (SELECT error_message FROM error_logs WHERE iteration_id=i.id ORDER BY id LIMIT 1)
                   AS error_message,
               (SELECT error_traceback FROM error_logs WHERE iteration_id=i.id ORDER BY id LIMIT 1)
                   AS error_traceback
        FROM experiments e
        LEFT JOIN generations i ON i.experiment_id=e.id
        WHERE e.llm_name IN ({placeholders})
          AND e.problem_id IN ({",".join("?" for _ in SYNTHESIS_FUNCTIONS)})
          AND e.dim IN ({",".join("?" for _ in SYNTHESIS_DIMENSIONS)})
          AND COALESCE(e.noise_std, 0.0) IN ({",".join("?" for _ in SYNTHESIS_NOISES)})
          AND e.mode IN ({",".join("?" for _ in SYNTHESIS_MODES)})
          AND e.prompt_strategy IN ({",".join("?" for _ in SYNTHESIS_SCAFFOLDS)})
        ORDER BY e.llm_name, e.problem_id, e.dim, e.noise_std, e.mode,
                 e.prompt_strategy, e.id, i.generation
    """
    parameters = (
        *SYNTHESIS_MODELS,
        *SYNTHESIS_FUNCTIONS,
        *SYNTHESIS_DIMENSIONS,
        *SYNTHESIS_NOISES,
        *SYNTHESIS_MODES,
        *SYNTHESIS_SCAFFOLDS,
    )
    uri = database.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        return [dict(row) for row in connection.execute(query, parameters)]


def analyze_synthesis_history(records: list[dict]) -> dict:
    """Calculate matched run-level improvements and generation coverage."""
    experiments: dict[int, dict] = {}
    configuration_sets: dict[str, set[tuple]] = {model: set() for model in SYNTHESIS_MODELS}
    for record in records:
        config = (
            int(record["problem_id"]),
            int(record["dimension"]),
            float(record["noise_coefficient"]),
            str(record["noise_model"]),
            str(record["information_mode"]),
            str(record["scaffold"]),
        )
        model = str(record["model_id"])
        configuration_sets[model].add(config)
        experiment = experiments.setdefault(
            int(record["experiment_id"]),
            {
                key: record[key]
                for key in (
                    "experiment_id",
                    "model_id",
                    "problem_id",
                    "dimension",
                    "noise_coefficient",
                    "noise_model",
                    "information_mode",
                    "scaffold",
                    "experiment_status",
                    "synthesis_seed",
                    "evaluation_budget",
                    "maximum_generations",
                    "true_optimum",
                )
            }
            | {"configuration": config, "candidates": []},
        )
        if record["iteration_id"] is not None:
            experiment["candidates"].append(record)

    absent_models = set(SYNTHESIS_MODELS) - {
        model for model, configurations in configuration_sets.items() if configurations
    }
    if absent_models:
        raise ValueError(f"No synthesis conditions found for models: {sorted(absent_models)}")
    recorded_common_configurations = set.intersection(
        *(configuration_sets[model] for model in SYNTHESIS_MODELS)
    )
    if not recorded_common_configurations:
        raise ValueError("The five LLMs have no matched synthesis configurations in the database.")

    candidate_history = []
    for experiment in experiments.values():
        candidates = sorted(experiment["candidates"], key=lambda row: row["generation"])
        config = experiment["configuration"]
        successes = [
            row
            for row in candidates
            if row["final_clean_optimality_gap"] is not None
            and math.isfinite(float(row["final_clean_optimality_gap"]))
        ]
        reference = successes[0] if successes else None
        analysis_successes = [
            row for row in successes if row["generation"] in SYNTHESIS_GENERATIONS
        ]
        champion = (
            min(
                analysis_successes,
                key=lambda row: (float(row["final_clean_optimality_gap"]), row["generation"]),
            )
            if analysis_successes
            else None
        )
        eligible = reference is not None and reference["generation"] in SYNTHESIS_GENERATIONS
        incumbent = None
        generation_ratios = {}
        for candidate in candidates:
            generation = int(candidate["generation"])
            gap = candidate["final_clean_optimality_gap"]
            succeeded = gap is not None and math.isfinite(float(gap))
            if succeeded:
                incumbent = float(gap) if incumbent is None else min(incumbent, float(gap))
            ratio = None
            if (
                reference is not None
                and generation >= int(reference["generation"])
                and incumbent is not None
            ):
                ratio = max(
                    float(reference["final_clean_optimality_gap"]), IMPROVEMENT_FLOOR
                ) / max(incumbent, IMPROVEMENT_FLOOR)
            generation_ratios[generation] = ratio
            candidate_history.append(
                {
                    **{
                        key: experiment[key]
                        for key in (
                            "experiment_id",
                            "model_id",
                            "problem_id",
                            "dimension",
                            "noise_coefficient",
                            "noise_model",
                            "information_mode",
                            "scaffold",
                            "experiment_status",
                            "synthesis_seed",
                            "evaluation_budget",
                            "maximum_generations",
                            "true_optimum",
                        )
                    },
                    "model": model_display_name(experiment["model_id"]),
                    "generation": generation,
                    "final_clean_optimality_gap": gap,
                    "candidate_succeeded": succeeded,
                    "is_matched_configuration": False,
                    "reference_generation": reference["generation"] if reference else "",
                    "reference_clean_gap": reference["final_clean_optimality_gap"]
                    if reference
                    else "",
                    "best_so_far_clean_gap": incumbent
                    if reference and generation >= reference["generation"]
                    else "",
                    "improvement_ratio": ratio if ratio is not None else "",
                    "achieved_tenfold_improvement": ratio >= 10 if ratio is not None else False,
                    "is_champion_generation": bool(
                        champion and generation == champion["generation"]
                    ),
                    "raw_fitness": candidate["raw_fitness"],
                    "relative_error": candidate["relative_error"],
                    "evaluations_used": candidate["evaluations_used"],
                    "runtime_seconds": candidate["runtime_seconds"],
                    "llm_generation_seconds": candidate["llm_generation_seconds"],
                    "timed_out": candidate["timed_out"],
                    "converged": candidate["converged"],
                    "algorithm_name": candidate["algorithm_name"],
                    "code_path": candidate["code_path"],
                    "iteration_id": candidate["iteration_id"],
                    "error_type": candidate["error_type"],
                    "error_message": candidate["error_message"],
                    "error_traceback": candidate["error_traceback"],
                }
            )
        if eligible and reference is not None:
            for generation in SYNTHESIS_GENERATIONS:
                if generation < reference["generation"]:
                    generation_ratios[generation] = None
                    continue
                best_gap = min(
                    float(row["final_clean_optimality_gap"])
                    for row in successes
                    if row["generation"] <= generation
                )
                generation_ratios[generation] = max(
                    float(reference["final_clean_optimality_gap"]), IMPROVEMENT_FLOOR
                ) / max(best_gap, IMPROVEMENT_FLOOR)
        experiment.update(
            candidates=candidates,
            reference_generation=reference["generation"] if reference else None,
            reference_gap=float(reference["final_clean_optimality_gap"]) if reference else None,
            eligible=eligible,
            champion_generation=int(champion["generation"]) if champion else None,
            generation_ratios=generation_ratios,
            matched=False,
        )

    reference_configurations = {
        model: {
            experiment["configuration"]
            for experiment in experiments.values()
            if experiment["model_id"] == model and experiment["eligible"]
        }
        for model in SYNTHESIS_MODELS
    }
    matched_configurations = set.intersection(
        *(reference_configurations[model] for model in SYNTHESIS_MODELS)
    )
    if not matched_configurations:
        raise ValueError(
            "The five LLMs have no matched configurations with a successful reference candidate "
            "in generations 1–10."
        )
    matched_experiment_ids = set()
    runs_by_model_noise: dict[tuple[str, float], list[dict]] = defaultdict(list)
    for experiment in experiments.values():
        experiment["matched"] = (
            experiment["eligible"] and experiment["configuration"] in matched_configurations
        )
        if experiment["matched"]:
            matched_experiment_ids.add(experiment["experiment_id"])
            runs_by_model_noise[
                experiment["model_id"], float(experiment["noise_coefficient"])
            ].append(experiment)
    for row in candidate_history:
        row["is_matched_configuration"] = row["experiment_id"] in matched_experiment_ids

    statistics = []
    curves = {noise: {} for noise in SYNTHESIS_NOISES}
    coverage = {}
    for noise in SYNTHESIS_NOISES:
        configs_for_noise = {config for config in matched_configurations if config[2] == noise}
        requested_configuration_count = (
            len(SYNTHESIS_FUNCTIONS)
            * len(SYNTHESIS_DIMENSIONS)
            * len(SYNTHESIS_MODES)
            * len(SYNTHESIS_SCAFFOLDS)
        )
        for model in SYNTHESIS_MODELS:
            runs = runs_by_model_noise[model, noise]
            configured_runs = [
                run
                for run in experiments.values()
                if run["model_id"] == model and float(run["noise_coefficient"]) == noise
            ]
            candidate_runs = [run for run in configured_runs if run["candidates"]]
            curve = []
            champion_counts = Counter(run["champion_generation"] for run in runs)
            for generation in SYNTHESIS_GENERATIONS:
                improvement_count = sum(
                    run["generation_ratios"].get(generation) is not None
                    and run["generation_ratios"][generation] >= 10
                    for run in runs
                )
                proportion = improvement_count / len(runs) if runs else None
                curve.append(proportion * 100 if proportion is not None else None)
                configured_at_generation = [
                    candidate
                    for run in configured_runs
                    for candidate in run["candidates"]
                    if candidate["generation"] == generation
                ]
                matched_at_generation = [
                    candidate
                    for run in runs
                    for candidate in run["candidates"]
                    if candidate["generation"] == generation
                ]
                statistics.append(
                    {
                        "model_id": model,
                        "model": model_display_name(model),
                        "noise_coefficient": noise,
                        "generation": generation,
                        "matched_configuration_count": len(configs_for_noise),
                        "configured_configuration_count": len(
                            {run["configuration"] for run in configured_runs}
                        ),
                        "requested_configuration_count": requested_configuration_count,
                        "unmatched_configuration_count": requested_configuration_count
                        - len(configs_for_noise),
                        "matched_function_ids": ";".join(map(str, SYNTHESIS_FUNCTIONS)),
                        "dimensions": ";".join(map(str, SYNTHESIS_DIMENSIONS)),
                        "information_modes": ";".join(SYNTHESIS_MODES),
                        "scaffolds": ";".join(SYNTHESIS_SCAFFOLDS),
                        "generation_order_rule": "1-based rank by persisted iterations.id within each experiment, matching the synthesis repository's ordering",
                        "reference_rule": "First generation with a finite final_error; runs without a reference through generation 10 are not in the matched improvement cohort",
                        "improvement_ratio_rule": "max(reference gap, 1e-12) / max(best-so-far gap, 1e-12) >= 10",
                        "improvement_threshold_ratio": 10,
                        "numerical_floor": IMPROVEMENT_FLOOR,
                        "experiment_count": len(runs),
                        "configured_experiment_count": len(configured_runs),
                        "configured_runs_with_reference": sum(
                            run["eligible"] for run in configured_runs
                        ),
                        "configured_runs_without_reference": sum(
                            not run["eligible"] for run in configured_runs
                        ),
                        "configured_completed_experiments": sum(
                            run["experiment_status"] == "completed" for run in configured_runs
                        ),
                        "configured_running_experiments": sum(
                            run["experiment_status"] == "running" for run in configured_runs
                        ),
                        "configured_failed_experiments": sum(
                            run["experiment_status"] == "failed" for run in configured_runs
                        ),
                        "unmatched_reference_configuration_count": len(
                            reference_configurations[model] - matched_configurations
                        ),
                        "runs_with_candidates": len(candidate_runs),
                        "runs_with_reference": len(runs),
                        "runs_without_reference": sum(
                            not run["eligible"] for run in configured_runs
                        ),
                        "runs_outside_matched_set": len(configured_runs) - len(runs),
                        "candidate_count_at_generation": len(configured_at_generation),
                        "matched_candidate_count_at_generation": len(matched_at_generation),
                        "successful_candidates_at_generation": sum(
                            row["final_clean_optimality_gap"] is not None
                            and math.isfinite(float(row["final_clean_optimality_gap"]))
                            for row in matched_at_generation
                        ),
                        "candidate_failure_count": sum(
                            row["final_clean_optimality_gap"] is None
                            or not math.isfinite(float(row["final_clean_optimality_gap"]))
                            for row in matched_at_generation
                        ),
                        "configured_candidate_failure_count": sum(
                            row["final_clean_optimality_gap"] is None
                            or not math.isfinite(float(row["final_clean_optimality_gap"]))
                            for row in configured_at_generation
                        ),
                        "champion_runs_reached_at_generation": champion_counts[generation],
                        "eligible_champion_runs": len(runs),
                        "tenfold_improvement_runs": improvement_count,
                        "tenfold_improvement_proportion": proportion,
                        "tenfold_improvement_percent": proportion * 100
                        if proportion is not None
                        else "",
                    }
                )
            curves[noise][model] = curve
            coverage[model, noise] = {
                "configured_experiments": len(configured_runs),
                "configured_runs_with_candidates": len(candidate_runs),
                "configured_runs_with_reference": sum(run["eligible"] for run in configured_runs),
                "configured_runs_without_reference": sum(
                    not run["eligible"] for run in configured_runs
                ),
                "configured_running_experiments": sum(
                    run["experiment_status"] == "running" for run in configured_runs
                ),
                "matched_configurations": len(configs_for_noise),
                "experiments": len(runs),
                "runs_with_reference": len(runs),
            }

    return {
        "statistics": statistics,
        "candidate_history": candidate_history,
        "curves": curves,
        "coverage": coverage,
        "matched_configurations": sorted(matched_configurations),
    }
