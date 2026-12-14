"""Read and summarize saved LLaMEA generation histories for publication."""

import math
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import numpy as np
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
    "is_complete_ten_generation_experiment",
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
    "matched_run_count",
    "matched_configuration_count",
    "reference_generation",
    "reference_clean_gap",
    "best_so_far_clean_gap",
    "relative_gap_reduction_percent",
    "is_improved_run",
    "mean_relative_gap_reduction_percent",
    "median_relative_gap_reduction_percent",
    "q25_relative_gap_reduction_percent",
    "q75_relative_gap_reduction_percent",
    "improved_run_count",
    "improved_run_percent",
    "runs_with_initial_gap_at_or_below_floor",
    "runs_with_best_gap_at_or_below_floor",
    "champion_generation",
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
    """Calculate reduction magnitude and improvement frequency on one shared cohort."""
    experiments: dict[int, dict] = {}
    configurations_by_model_noise: dict[tuple[str, float], set[tuple]] = {
        (model, noise): set() for model in SYNTHESIS_MODELS for noise in SYNTHESIS_NOISES
    }
    for record in records:
        config = (
            int(record["problem_id"]),
            int(record["dimension"]),
            str(record["information_mode"]),
            str(record["scaffold"]),
        )
        model = str(record["model_id"])
        noise = float(record["noise_coefficient"])
        configurations_by_model_noise[model, noise].add(config)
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

    empty_cohorts = [
        (model, noise)
        for model in SYNTHESIS_MODELS
        for noise in SYNTHESIS_NOISES
        if not configurations_by_model_noise[model, noise]
    ]
    if empty_cohorts:
        raise ValueError(f"No synthesis conditions found for model/noise cohorts: {empty_cohorts}")

    history_by_experiment = {}
    for experiment in experiments.values():
        candidates = sorted(experiment["candidates"], key=lambda row: row["generation"])
        generations = [int(candidate["generation"]) for candidate in candidates]
        is_complete = (
            str(experiment["experiment_status"]).lower() == "completed"
            and experiment["maximum_generations"] == len(SYNTHESIS_GENERATIONS)
            and generations == list(SYNTHESIS_GENERATIONS)
        )
        successes = [
            candidate
            for candidate in candidates
            if candidate["final_clean_optimality_gap"] is not None
            and math.isfinite(float(candidate["final_clean_optimality_gap"]))
        ]
        reference = successes[0] if successes else None
        analysis_successes = [
            candidate for candidate in successes if candidate["generation"] in SYNTHESIS_GENERATIONS
        ]
        champion = (
            min(
                analysis_successes,
                key=lambda candidate: (
                    float(candidate["final_clean_optimality_gap"]),
                    candidate["generation"],
                ),
            )
            if analysis_successes
            else None
        )

        reference_gap = (
            float(reference["final_clean_optimality_gap"]) if reference is not None else None
        )
        reference_generation = int(reference["generation"]) if reference is not None else None
        best_gap = None
        best_gap_by_generation = {}
        relative_by_generation = {}
        improved_by_generation = {}
        candidate_rows = []
        for candidate in candidates:
            generation = int(candidate["generation"])
            gap = candidate["final_clean_optimality_gap"]
            succeeded = gap is not None and math.isfinite(float(gap))
            if succeeded:
                best_gap = float(gap) if best_gap is None else min(best_gap, float(gap))
            best_gap_by_generation[generation] = best_gap

            if reference_gap is None or generation < reference_generation:
                reduction = 0.0
                improved = False
            else:
                floored_best = max(float(best_gap), IMPROVEMENT_FLOOR)
                floored_reference = max(reference_gap, IMPROVEMENT_FLOOR)
                reduction = 100.0 * (1.0 - floored_best / floored_reference)
                reduction = float(np.clip(reduction, 0.0, 100.0))
                improved = floored_best < floored_reference
            relative_by_generation[generation] = reduction
            improved_by_generation[generation] = improved
            candidate_rows.append(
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
                    "is_complete_ten_generation_experiment": is_complete,
                    "generation": generation,
                    "reference_generation": reference_generation if reference_generation else "",
                    "reference_clean_gap": reference_gap if reference_gap is not None else "",
                    "best_so_far_clean_gap": best_gap if best_gap is not None else "",
                    "relative_gap_reduction_percent": reduction,
                    "is_improved_run": improved,
                    "candidate_succeeded": succeeded,
                    "is_matched_configuration": False,
                    "matched_run_count": 0,
                    "matched_configuration_count": 0,
                    "median_relative_gap_reduction_percent": "",
                    "q25_relative_gap_reduction_percent": "",
                    "q75_relative_gap_reduction_percent": "",
                    "mean_relative_gap_reduction_percent": "",
                    "improved_run_count": 0,
                    "improved_run_percent": 0.0,
                    "runs_with_initial_gap_at_or_below_floor": 0,
                    "runs_with_best_gap_at_or_below_floor": 0,
                    "champion_generation": int(champion["generation"]) if champion else "",
                    "is_champion_generation": bool(
                        champion and generation == int(champion["generation"])
                    ),
                    "raw_fitness": candidate["raw_fitness"],
                    "final_clean_optimality_gap": gap,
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

        complete_with_reference = is_complete and reference is not None
        experiment.update(
            candidates=candidates,
            is_complete_ten_generation=is_complete,
            reference_generation=reference_generation,
            reference_gap=reference_gap,
            eligible=complete_with_reference,
            champion_generation=int(champion["generation"]) if champion else None,
            best_gap_by_generation=best_gap_by_generation,
            relative_by_generation=relative_by_generation,
            improved_by_generation=improved_by_generation,
            candidate_history=candidate_rows,
            matched=False,
        )
        history_by_experiment[experiment["experiment_id"]] = candidate_rows

    # A configuration is included only when every model has a complete, successful
    # run for it at both noise levels. This fixes the denominator across all panels.
    eligible_by_model_noise: dict[tuple[str, float], set[tuple]] = {
        (model, noise): set() for model in SYNTHESIS_MODELS for noise in SYNTHESIS_NOISES
    }
    for experiment in experiments.values():
        if experiment["eligible"]:
            eligible_by_model_noise[
                experiment["model_id"], float(experiment["noise_coefficient"])
            ].add(experiment["configuration"])
    matched_configurations = set.intersection(*eligible_by_model_noise.values())
    if not matched_configurations:
        raise ValueError(
            "The five LLMs have no matched completed ten-generation configurations "
            "with a successful clean evaluation."
        )

    matched_experiment_ids = set()
    runs_by_model_noise: dict[tuple[str, float], list[dict]] = defaultdict(list)
    matched_per_cell: dict[tuple[str, float], Counter] = defaultdict(Counter)
    for experiment in experiments.values():
        experiment["matched"] = (
            experiment["eligible"] and experiment["configuration"] in matched_configurations
        )
        if experiment["matched"]:
            matched_experiment_ids.add(experiment["experiment_id"])
            runs_by_model_noise[
                experiment["model_id"], float(experiment["noise_coefficient"])
            ].append(experiment)
            matched_per_cell[experiment["model_id"], float(experiment["noise_coefficient"])][
                experiment["configuration"]
            ] += 1

    duplicate_cells = {
        cell: {config: count for config, count in counts.items() if count != 1}
        for cell, counts in matched_per_cell.items()
        if any(count != 1 for count in counts.values())
    }
    if duplicate_cells:
        raise ValueError(f"Matched synthesis configurations have duplicate runs: {duplicate_cells}")

    requested_configuration_count = (
        len(SYNTHESIS_FUNCTIONS)
        * len(SYNTHESIS_DIMENSIONS)
        * len(SYNTHESIS_MODES)
        * len(SYNTHESIS_SCAFFOLDS)
    )
    statistics = []
    curves = {noise: {} for noise in SYNTHESIS_NOISES}
    coverage = {}
    for noise in SYNTHESIS_NOISES:
        configs_for_noise = matched_configurations
        for model in SYNTHESIS_MODELS:
            runs = runs_by_model_noise[model, noise]
            configured_runs = [
                experiment
                for experiment in experiments.values()
                if experiment["model_id"] == model
                and float(experiment["noise_coefficient"]) == noise
            ]
            complete_runs = [
                experiment
                for experiment in configured_runs
                if experiment["is_complete_ten_generation"]
            ]
            reference_runs = [
                experiment
                for experiment in complete_runs
                if experiment["reference_gap"] is not None
            ]
            curves_for_model = {
                "mean_reduction": [],
                "improved_run_percent": [],
                "median": [],
                "q25": [],
                "q75": [],
            }
            champion_counts = Counter(run["champion_generation"] for run in runs)

            for generation in SYNTHESIS_GENERATIONS:
                values = np.asarray(
                    [run["relative_by_generation"][generation] for run in runs], dtype=float
                )
                median = float(np.median(values)) if values.size else None
                mean = float(np.mean(values)) if values.size else None
                q25 = float(np.quantile(values, 0.25)) if values.size else None
                q75 = float(np.quantile(values, 0.75)) if values.size else None
                improved_count = sum(run["improved_by_generation"][generation] for run in runs)
                improved_percent = 100.0 * improved_count / len(runs) if runs else None
                initial_floor_count = sum(run["reference_gap"] <= IMPROVEMENT_FLOOR for run in runs)
                best_floor_count = sum(
                    run["best_gap_by_generation"].get(generation) is not None
                    and run["best_gap_by_generation"][generation] <= IMPROVEMENT_FLOOR
                    for run in runs
                )
                candidate_failures = sum(
                    candidate["final_clean_optimality_gap"] is None
                    or not math.isfinite(float(candidate["final_clean_optimality_gap"]))
                    for run in runs
                    for candidate in run["candidates"]
                    if int(candidate["generation"]) == generation
                )
                configured_failures = sum(
                    candidate["final_clean_optimality_gap"] is None
                    or not math.isfinite(float(candidate["final_clean_optimality_gap"]))
                    for run in configured_runs
                    for candidate in run["candidates"]
                    if int(candidate["generation"]) == generation
                )
                statistics.append(
                    {
                        "model_id": model,
                        "model": model_display_name(model),
                        "noise_coefficient": noise,
                        "generation": generation,
                        "requested_configuration_count": requested_configuration_count,
                        "matched_configuration_count": len(configs_for_noise),
                        "unmatched_configuration_count": requested_configuration_count
                        - len(configs_for_noise),
                        "completed_ten_generation_experiment_count": len(complete_runs),
                        "completed_ten_generation_runs_with_reference_count": len(reference_runs),
                        "matched_run_count": len(runs),
                        "configured_experiment_count": len(configured_runs),
                        "configured_runs_without_reference_count": sum(
                            run["reference_gap"] is None for run in complete_runs
                        ),
                        "configured_incomplete_or_failed_experiment_count": len(configured_runs)
                        - len(complete_runs),
                        "matched_function_ids": ";".join(map(str, SYNTHESIS_FUNCTIONS)),
                        "matched_configuration_ids": ";".join(
                            ":".join(map(str, config)) for config in sorted(matched_configurations)
                        ),
                        "dimensions": ";".join(map(str, SYNTHESIS_DIMENSIONS)),
                        "information_modes": ";".join(SYNTHESIS_MODES),
                        "scaffolds": ";".join(SYNTHESIS_SCAFFOLDS),
                        "generation_order_rule": "1-based rank by persisted iterations.id within each experiment, matching the synthesis repository's ordering",
                        "eligibility_rule": "experiment status completed, maximum_generations=10, exactly ten recorded generation rows, and at least one finite clean returned-solution gap",
                        "reference_rule": "First generation with a finite clean returned-solution optimality gap",
                        "relative_improvement_rule": "100 * (1 - max(best-so-far gap, epsilon) / max(initial gap, epsilon)); zero before first success",
                        "improved_run_rule": "A synthesis run is improved when max(best-so-far gap, epsilon) is strictly less than max(reference gap, epsilon)",
                        "matched_cohort_rule": "Intersection of eligible problem, dimension, information mode, and scaffold configurations across all five models and both noise coefficients",
                        "numerical_floor": IMPROVEMENT_FLOOR,
                        "mean_relative_gap_reduction_percent": mean if mean is not None else "",
                        "median_relative_gap_reduction_percent": median
                        if median is not None
                        else "",
                        "q25_relative_gap_reduction_percent": q25 if q25 is not None else "",
                        "q75_relative_gap_reduction_percent": q75 if q75 is not None else "",
                        "improved_run_count": improved_count,
                        "improved_run_percent": improved_percent
                        if improved_percent is not None
                        else "",
                        "runs_with_initial_gap_at_or_below_floor": initial_floor_count,
                        "runs_with_best_gap_at_or_below_floor": best_floor_count,
                        "candidate_failure_count": candidate_failures,
                        "configured_candidate_failure_count": configured_failures,
                        "champion_runs_reached_at_generation": champion_counts[generation],
                    }
                )
                if median is not None:
                    for run in runs:
                        for candidate_row in history_by_experiment[run["experiment_id"]]:
                            if candidate_row["generation"] == generation:
                                candidate_row.update(
                                    matched_run_count=len(runs),
                                    matched_configuration_count=len(configs_for_noise),
                                    mean_relative_gap_reduction_percent=mean,
                                    median_relative_gap_reduction_percent=median,
                                    q25_relative_gap_reduction_percent=q25,
                                    q75_relative_gap_reduction_percent=q75,
                                    improved_run_count=improved_count,
                                    improved_run_percent=improved_percent,
                                    runs_with_initial_gap_at_or_below_floor=initial_floor_count,
                                    runs_with_best_gap_at_or_below_floor=best_floor_count,
                                )
                curves_for_model["mean_reduction"].append(mean)
                curves_for_model["improved_run_percent"].append(improved_percent)
                curves_for_model["median"].append(median)
                curves_for_model["q25"].append(q25)
                curves_for_model["q75"].append(q75)

            for metric_name in ("mean_reduction", "improved_run_percent"):
                values = np.asarray(curves_for_model[metric_name], dtype=float)
                if np.any(np.diff(values) < -1e-10):
                    raise ValueError(
                        f"{metric_name} must be non-decreasing for {model}, σ={noise}."
                    )
                if np.any((values < 0.0) | (values > 100.0)):
                    raise ValueError(
                        f"{metric_name} must remain within 0–100 for {model}, σ={noise}."
                    )

            curves[noise][model] = curves_for_model
            coverage[model, noise] = {
                "requested_configurations": requested_configuration_count,
                "configured_experiments": len(configured_runs),
                "completed_ten_generation_experiments": len(complete_runs),
                "completed_ten_generation_runs_with_reference": len(reference_runs),
                "completed_ten_generation_runs_without_reference": len(complete_runs)
                - len(reference_runs),
                "incomplete_or_failed_experiments": len(configured_runs) - len(complete_runs),
                "matched_configurations": len(configs_for_noise),
                "matched_runs": len(runs),
                "matched_runs_with_initial_gap_at_or_below_floor": sum(
                    run["reference_gap"] <= IMPROVEMENT_FLOOR for run in runs
                ),
            }

    candidate_history = [row for rows in history_by_experiment.values() for row in rows]
    for row in candidate_history:
        row["is_matched_configuration"] = row["experiment_id"] in matched_experiment_ids

    return {
        "statistics": statistics,
        "candidate_history": candidate_history,
        "curves": curves,
        "coverage": coverage,
        "matched_configurations": sorted(matched_configurations),
        "matched_experiment_ids": sorted(matched_experiment_ids),
    }
