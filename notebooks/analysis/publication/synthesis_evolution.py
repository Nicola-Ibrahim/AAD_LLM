"""Read and summarize saved LLaMEA generation histories for publication."""

import json
import math
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import numpy as np
from notebooks.analysis.publication.plan import CORE_MODELS, model_display_name

from benchmark.domain.services.ecdf import EcdfConvergenceEngine

SYNTHESIS_MODELS = (*CORE_MODELS, "anthropic.claude-sonnet-5-5")
SYNTHESIS_FUNCTIONS = (1, 8, 11, 15, 21)
SYNTHESIS_DIMENSIONS = (10, 50)
SYNTHESIS_NOISES = (0.0, 0.2)
SYNTHESIS_MODES = ("explicit", "implicit")
SYNTHESIS_SCAFFOLDS = ("baseline", "vectorization")
SYNTHESIS_GENERATIONS = tuple(range(1, 11))
SYNTHESIS_ACCURACY_TARGETS = tuple(map(float, np.logspace(-8, 2, 51)))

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
    "best_so_far_clean_optimality_gap",
    "fixed_accuracy_targets",
    "attained_accuracy_target_count",
    "total_accuracy_target_count",
    "individual_accuracy_target_attainment_percent",
    "aggregate_attained_experiment_target_pair_count",
    "aggregate_total_experiment_target_pair_count",
    "aggregate_accuracy_target_attainment_percent",
    "initial_aggregate_accuracy_target_attainment_percent",
    "final_aggregate_accuracy_target_attainment_percent",
    "change_in_attainment_percentage_points",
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
    """Calculate fixed-target attainment over completed, fully matched synthesis runs."""
    experiments: dict[int, dict] = {}
    for record in records:
        config = (
            int(record["problem_id"]),
            int(record["dimension"]),
            str(record["information_mode"]),
            str(record["scaffold"]),
        )
        model = str(record["model_id"])
        noise = float(record["noise_coefficient"])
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

    history_by_experiment = {}
    for experiment in experiments.values():
        candidates = sorted(experiment["candidates"], key=lambda row: row["generation"])
        generations = [int(candidate["generation"]) for candidate in candidates]
        is_complete = (
            str(experiment["experiment_status"]).lower() == "completed"
            and experiment["maximum_generations"] == len(SYNTHESIS_GENERATIONS)
            and generations == list(SYNTHESIS_GENERATIONS)
        )
        successful_candidates = [
            candidate
            for candidate in candidates
            if candidate["final_clean_optimality_gap"] is not None
            and math.isfinite(float(candidate["final_clean_optimality_gap"]))
        ]
        best_gap = None
        best_gap_by_generation = {}
        candidate_rows = []
        for candidate in candidates:
            generation = int(candidate["generation"])
            gap = candidate["final_clean_optimality_gap"]
            succeeded = gap is not None and math.isfinite(float(gap))
            if succeeded:
                best_gap = float(gap) if best_gap is None else min(best_gap, float(gap))
            best_gap_by_generation[generation] = best_gap
            attained_count = (
                sum(best_gap <= target for target in SYNTHESIS_ACCURACY_TARGETS)
                if best_gap is not None
                else 0
            )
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
                    "candidate_succeeded": succeeded,
                    "is_matched_configuration": False,
                    "matched_run_count": 0,
                    "matched_configuration_count": 0,
                    "best_so_far_clean_optimality_gap": best_gap if best_gap is not None else "",
                    "fixed_accuracy_targets": json.dumps(SYNTHESIS_ACCURACY_TARGETS),
                    "attained_accuracy_target_count": attained_count,
                    "total_accuracy_target_count": len(SYNTHESIS_ACCURACY_TARGETS),
                    "individual_accuracy_target_attainment_percent": (
                        100.0 * attained_count / len(SYNTHESIS_ACCURACY_TARGETS)
                    ),
                    "aggregate_attained_experiment_target_pair_count": "",
                    "aggregate_total_experiment_target_pair_count": "",
                    "aggregate_accuracy_target_attainment_percent": "",
                    "initial_aggregate_accuracy_target_attainment_percent": "",
                    "final_aggregate_accuracy_target_attainment_percent": "",
                    "change_in_attainment_percentage_points": "",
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

        experiment.update(
            candidates=candidates,
            is_complete_ten_generation=is_complete,
            successful_candidate_count=len(successful_candidates),
            eligible=is_complete,
            best_gap_by_generation=best_gap_by_generation,
            candidate_history=candidate_rows,
            matched=False,
        )
        history_by_experiment[experiment["experiment_id"]] = candidate_rows

    # Match complete ten-generation configurations across all models and both noises.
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
        raise ValueError("The five LLMs have no matched completed ten-generation configurations.")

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
    targets = np.asarray(SYNTHESIS_ACCURACY_TARGETS, dtype=float)
    target_text = json.dumps(SYNTHESIS_ACCURACY_TARGETS, separators=(",", ":"))
    for noise in SYNTHESIS_NOISES:
        configs_for_noise = matched_configurations
        for model in SYNTHESIS_MODELS:
            runs = runs_by_model_noise[model, noise]
            if len(runs) != len(configs_for_noise):
                raise ValueError(
                    f"Expected one completed run per matched configuration for {model}, σ={noise}; "
                    f"found {len(runs)} runs for {len(configs_for_noise)} configurations."
                )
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
            best_gaps = np.asarray(
                [
                    [
                        np.inf
                        if run["best_gap_by_generation"][generation] is None
                        else run["best_gap_by_generation"][generation]
                        for generation in SYNTHESIS_GENERATIONS
                    ]
                    for run in runs
                ],
                dtype=float,
            )
            attainment = 100.0 * EcdfConvergenceEngine._ecdf_from_interpolated(best_gaps, targets)
            attained_pairs = np.sum(best_gaps[:, :, None] <= targets[None, None, :], axis=(0, 2))
            pair_denominator = len(runs) * len(targets)
            if not np.allclose(attainment, 100.0 * attained_pairs / pair_denominator):
                raise ValueError(
                    f"Target-attainment counts do not match rates for {model}, σ={noise}."
                )
            if np.any(np.diff(attainment) < -1e-10) or np.any(
                (attainment < 0) | (attainment > 100)
            ):
                raise ValueError(
                    f"Target attainment must be non-decreasing and in 0–100 for {model}, σ={noise}."
                )

            first_attainment = float(attainment[0])
            final_attainment = float(attainment[-1])
            change_pp = final_attainment - first_attainment
            matched_ids = [run["experiment_id"] for run in runs]
            config_ids = [list(config) for config in sorted(matched_configurations)]
            curves[noise][model] = {"attainment_percent": attainment.tolist()}

            for generation_index, generation in enumerate(SYNTHESIS_GENERATIONS):
                candidates_at_generation = [
                    next(
                        candidate
                        for candidate in run["candidates"]
                        if int(candidate["generation"]) == generation
                    )
                    for run in runs
                ]
                candidate_gaps = {
                    str(run["experiment_id"]): (
                        float(candidate["final_clean_optimality_gap"])
                        if candidate["final_clean_optimality_gap"] is not None
                        and math.isfinite(float(candidate["final_clean_optimality_gap"]))
                        else None
                    )
                    for run, candidate in zip(runs, candidates_at_generation, strict=True)
                }
                best_gaps_by_experiment = {
                    str(run["experiment_id"]): run["best_gap_by_generation"][generation]
                    for run in runs
                }
                successful_count = sum(gap is not None for gap in candidate_gaps.values())
                statistics.append(
                    {
                        "model_id": model,
                        "model": model_display_name(model),
                        "noise_coefficient": noise,
                        "generation": generation,
                        "requested_configuration_count": requested_configuration_count,
                        "configured_experiment_count": len(configured_runs),
                        "completed_ten_generation_experiment_count": len(complete_runs),
                        "incomplete_or_failed_experiment_count": len(configured_runs)
                        - len(complete_runs),
                        "matched_configuration_count": len(matched_configurations),
                        "matched_experiment_count": len(runs),
                        "matched_runs_without_successful_candidate_count": sum(
                            run["successful_candidate_count"] == 0 for run in runs
                        ),
                        "matched_experiment_ids": ";".join(map(str, matched_ids)),
                        "matched_configuration_ids": json.dumps(config_ids, separators=(",", ":")),
                        "matched_function_ids": ";".join(
                            map(str, sorted({config[0] for config in matched_configurations}))
                        ),
                        "matched_dimensions": ";".join(
                            map(str, sorted({config[1] for config in matched_configurations}))
                        ),
                        "matched_information_modes": ";".join(
                            sorted({config[2] for config in matched_configurations})
                        ),
                        "matched_scaffolds": ";".join(
                            sorted({config[3] for config in matched_configurations})
                        ),
                        "requested_function_ids": ";".join(map(str, SYNTHESIS_FUNCTIONS)),
                        "requested_dimensions": ";".join(map(str, SYNTHESIS_DIMENSIONS)),
                        "requested_information_modes": ";".join(SYNTHESIS_MODES),
                        "requested_scaffolds": ";".join(SYNTHESIS_SCAFFOLDS),
                        "fixed_accuracy_targets": target_text,
                        "candidate_count": len(candidates_at_generation),
                        "successful_candidate_count": successful_count,
                        "failed_candidate_count": len(candidates_at_generation) - successful_count,
                        "candidate_optimality_gaps_by_experiment": json.dumps(
                            candidate_gaps, separators=(",", ":")
                        ),
                        "best_so_far_optimality_gaps_by_experiment": json.dumps(
                            best_gaps_by_experiment, separators=(",", ":")
                        ),
                        "attained_experiment_target_pair_count": int(
                            attained_pairs[generation_index]
                        ),
                        "total_experiment_target_pair_count": pair_denominator,
                        "accuracy_target_attainment_percent": float(attainment[generation_index]),
                        "initial_accuracy_target_attainment_percent": first_attainment,
                        "final_accuracy_target_attainment_percent": final_attainment,
                        "change_in_attainment_percentage_points": change_pp,
                        "attainment_rule": "An experiment-target pair is attained when its best-so-far finite clean returned-solution optimality gap is <= the fixed target; a run with no successful candidates contributes zero attained pairs.",
                        "matched_cohort_rule": "Completed ten-generation problem, dimension, information-mode, and scaffold configurations present for every model at both noise coefficients.",
                        "generation_order_rule": "1-based rank by persisted iterations.id within each experiment.",
                    }
                )

                for run, candidate in zip(runs, candidates_at_generation, strict=True):
                    row = next(
                        item
                        for item in history_by_experiment[run["experiment_id"]]
                        if item["generation"] == generation
                    )
                    best = run["best_gap_by_generation"][generation]
                    attained = sum(best <= target for target in targets) if best is not None else 0
                    row.update(
                        is_matched_configuration=True,
                        matched_run_count=len(runs),
                        matched_configuration_count=len(matched_configurations),
                        best_so_far_clean_optimality_gap=best if best is not None else "",
                        fixed_accuracy_targets=target_text,
                        attained_accuracy_target_count=attained,
                        total_accuracy_target_count=len(targets),
                        individual_accuracy_target_attainment_percent=100.0
                        * attained
                        / len(targets),
                        aggregate_attained_experiment_target_pair_count=int(
                            attained_pairs[generation_index]
                        ),
                        aggregate_total_experiment_target_pair_count=pair_denominator,
                        aggregate_accuracy_target_attainment_percent=float(
                            attainment[generation_index]
                        ),
                        initial_aggregate_accuracy_target_attainment_percent=first_attainment,
                        final_aggregate_accuracy_target_attainment_percent=final_attainment,
                        change_in_attainment_percentage_points=change_pp,
                    )
            coverage[model, noise] = {
                "requested_configurations": requested_configuration_count,
                "configured_experiments": len(configured_runs),
                "completed_ten_generation_experiments": len(complete_runs),
                "completed_ten_generation_runs_without_successful_candidate": sum(
                    run["successful_candidate_count"] == 0 for run in complete_runs
                ),
                "incomplete_or_failed_experiments": len(configured_runs) - len(complete_runs),
                "matched_configurations": len(configs_for_noise),
                "matched_runs": len(runs),
                "matched_experiment_ids": [run["experiment_id"] for run in runs],
                "matched_configuration_ids": [list(config) for config in sorted(configs_for_noise)],
                "total_experiment_target_pair_count": len(runs) * len(targets),
            }

    candidate_history = [row for rows in history_by_experiment.values() for row in rows]
    for row in candidate_history:
        row["is_matched_configuration"] = row["experiment_id"] in matched_experiment_ids

    for model in SYNTHESIS_MODELS:
        for noise in SYNTHESIS_NOISES:
            denominators = {
                row["total_experiment_target_pair_count"]
                for row in statistics
                if row["model_id"] == model and row["noise_coefficient"] == noise
            }
            if len(denominators) != 1:
                raise ValueError(
                    f"Target-attainment denominators vary by generation for {model}, σ={noise}."
                )

    return {
        "statistics": statistics,
        "candidate_history": candidate_history,
        "curves": curves,
        "coverage": coverage,
        "matched_configurations": sorted(matched_configurations),
        "matched_experiment_ids": sorted(matched_experiment_ids),
        "accuracy_targets": list(SYNTHESIS_ACCURACY_TARGETS),
    }
