"""Coordinate publication analysis and write figure, evidence, and curve artifacts."""

import csv
import gzip
import hashlib
import json
import struct
import zlib
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import plotly.io as pio
from notebooks.analysis.publication.analysis import (
    CONVERGENCE_RULE,
    DEFAULT_BUDGET,
    GRID_POINTS,
    OBSERVATION_RULE,
    TARGET_RULE,
    PublicationAnalysis,
    PublicationPanel,
)
from notebooks.analysis.publication.data import SCHEDULE, Discovery, PublicationData
from notebooks.analysis.publication.plan import (
    CORE_PROBLEMS,
    PublicationFigure,
    PublicationPlanner,
    model_display_name,
)
from notebooks.analysis.publication.render import FigureRenderer
from notebooks.analysis.publication.synthesis_evolution import (
    CANDIDATE_HISTORY_FIELDS,
    SYNTHESIS_ACCURACY_TARGETS,
    SYNTHESIS_FUNCTIONS,
    SYNTHESIS_MODELS,
    SYNTHESIS_NOISES,
    analyze_synthesis_history,
    load_synthesis_history,
)


def _numbers(array: np.ndarray) -> list[float | str]:
    """Preserve nonfinite states in valid JSON."""
    return [
        float(value)
        if np.isfinite(value)
        else "NaN"
        if np.isnan(value)
        else "Infinity"
        if value > 0
        else "-Infinity"
        for value in array
    ]


def _target_metadata(targets: dict[int, list[float]], sources: list[dict]):
    """Assign stable IDs to exact per-function arrays and their deduplicated sources."""
    by_function: dict[int, dict[str, dict]] = defaultdict(dict)
    for source in sources:
        problem = int(source["problem_id"])
        path = str(source["provenance_path"])
        by_function[problem][path] = {
            "model": source["model"],
            "problem_id": problem,
            "dimension": source["dimension"],
            "noise_std": source["noise_std"],
            "mode": source["mode"],
            "strategy": source["strategy"],
            "provenance_path": path,
            "trial_schedule": source["trial_schedule"],
        }
    ids, conditions = {}, {}
    for problem, values in sorted(targets.items()):
        records = [values for _, values in sorted(by_function[problem].items())]
        if not records:
            raise ValueError(f"No source provenance for target array f{problem}")
        identity = {
            "function": problem,
            "targets": [float(value) for value in values],
            "sources": [
                {"provenance_path": row["provenance_path"], "trial_schedule": row["trial_schedule"]}
                for row in records
            ],
            "rule": TARGET_RULE,
        }
        ids[problem] = (
            "target-"
            + hashlib.sha256(
                json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()[:16]
        )
        conditions[problem] = records
    return ids, conditions


# Evidence artifact schemas.
_CONDITION = ("model", "problem_id", "dimension", "noise_std", "mode", "strategy")
_FAILURE = (
    "champion_experiment_id",
    "champion_iteration_id",
    "algorithm_name",
    "instance_id",
    "seed",
    "runtime_seconds",
    "timeout_seconds",
    "evaluations_used",
    "error_type",
    "error_message",
    "trace_availability",
    "eligible_condition",
    "provenance_path",
)
_CONDITION_METRICS = (
    "trial_count",
    "evaluation_budget",
    "final_ecdf_attainment",
    "target_set_id",
    "final_median_clean_best_so_far_gap",
    "final_q25_clean_best_so_far_gap",
    "final_q75_clean_best_so_far_gap",
    "successful_executions",
    "terminally_unsuccessful_executions",
    "terminally_unsuccessful_with_progress",
    "terminally_unsuccessful_without_observations",
    "trials_without_valid_observations",
    "timeout_seconds",
    "recorded_timeouts",
    "execution_contract",
    "has_unknown_timeout",
)

_PROMPT_ENVIRONMENT_CONFIGURATIONS = (
    ("Explicit Baseline", "explicit", "baseline"),
    ("Explicit Thinking", "explicit", "thinking"),
    ("Explicit Vectorization", "explicit", "vectorization"),
    ("Explicit Guided", "explicit", "guided"),
    ("Implicit Baseline", "implicit", "baseline"),
    ("Implicit Thinking", "implicit", "thinking"),
    ("Implicit Vectorization", "implicit", "vectorization"),
    ("Implicit Guided", "implicit", "guided"),
)

_DATASET_SCHEMA_VERSION = "1.0"
_TRACE_BATCH_ROWS = 65_536


class PublicationExporter:
    """Export publication figures and their evidence from saved benchmark data."""

    def __init__(self, root: Path, *, output: Path | None = None) -> None:
        self.root = root.resolve()
        self.output = (output or self.root / "results" / "thesis_figures").resolve()
        self._reject_thesis_destination(self.output)

    def _reject_thesis_destination(self, destination: Path) -> None:
        """Keep publication artifacts out of the manually curated thesis tree."""
        thesis_root = (self.root / "writing" / "thesis").resolve()
        if destination.resolve().is_relative_to(thesis_root):
            raise ValueError(
                "Publication exports must stay outside writing/thesis; use results/thesis_figures."
            )

    @staticmethod
    def _write_png(figure, path: Path) -> Path:
        """Render a high-resolution PNG with 300 DPI metadata."""
        raster = figure.to_image(format="png", scale=4)
        pixels_per_metre = round(300 / 0.0254)
        chunk_data = b"pHYs" + struct.pack(">IIB", pixels_per_metre, pixels_per_metre, 1)
        density = struct.pack(">I", 9) + chunk_data + struct.pack(">I", zlib.crc32(chunk_data))
        if not raster.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Kaleido did not return a PNG.")
        chunks = [raster[:8]]
        offset = 8
        while offset < len(raster):
            length = struct.unpack_from(">I", raster, offset)[0]
            end = offset + length + 12
            kind = raster[offset + 4 : offset + 8]
            if kind != b"pHYs":
                chunks.append(raster[offset:end])
            if kind == b"IHDR":
                chunks.append(density)
            offset = end
        path.write_bytes(b"".join(chunks))
        return path

    def _validate_successful_paths(
        self, rows: list[dict], *, staged_directory: Path | None = None
    ) -> None:
        successful = [row for row in rows if row["status"] == "exported"]
        paths = [(self.root / row["path"]).resolve() for row in successful]
        if len(paths) != len(set(paths)):
            raise ValueError("Successful manifest entries do not have unique PNG paths.")
        for row, path in zip(successful, paths, strict=True):
            if (
                not path.is_relative_to(self.output)
                or path.suffix.lower() != ".png"
                or path.name != row["filename"]
                or not path.is_file()
                and not (
                    staged_directory is not None and (staged_directory / row["filename"]).is_file()
                )
            ):
                raise ValueError(f"A successful manifest entry does not map to its PNG: {row}")

    @staticmethod
    def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict]) -> None:
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    def _write_publication_zip(self) -> Path:
        """Package the current publication outputs after their staged export succeeds."""
        archive = self.output / "publication_figures.zip"
        temporary = self.output / ".publication_figures.zip.tmp"
        files = sorted(
            path
            for path in self.output.rglob("*")
            if path.is_file() and path not in {archive, temporary}
        )
        try:
            with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=6) as output_zip:
                for path in files:
                    output_zip.write(path, path.relative_to(self.output))
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
        return archive

    def _write_synthesis_evolution(
        self, output: Path, renderer: FigureRenderer
    ) -> tuple[dict, dict]:
        """Create Figure 09 and export its matched synthesis history and statistics."""
        records = load_synthesis_history(self.root)
        results = analyze_synthesis_history(records)
        filename = "09_synthesis_evolution.png"
        self._write_png(
            renderer.build_synthesis_evolution(results["curves"], models=SYNTHESIS_MODELS),
            output / filename,
        )
        stats_path = output / "synthesis_evolution_statistics.csv"
        self._write_csv(stats_path, tuple(results["statistics"][0]), results["statistics"])
        history_path = output / "synthesis_candidate_history.csv"
        self._write_csv(
            history_path,
            CANDIDATE_HISTORY_FIELDS,
            results["candidate_history"],
        )
        coverage_by_noise = {
            f"sigma_{noise:g}": {
                model: results["coverage"][model, noise] for model in SYNTHESIS_MODELS
            }
            for noise in SYNTHESIS_NOISES
        }
        manifest_row = {
            "group": "publication",
            "figure": "09_synthesis_evolution",
            "filename": filename,
            "kind": "synthesis_evolution",
            "purpose": "Percentage of experiment–accuracy-target pairs attained by the best-so-far synthesis candidate at each generation.",
            "limitation": "Only completed ten-generation configurations shared across all five LLMs and both noise conditions enter the figure; completed experiments without a successful candidate remain in the matched denominator and contribute zero attainment until success.",
            "functions": ";".join(
                map(str, sorted({config[0] for config in results["matched_configurations"]}))
            ),
            "budget": "varies as recorded",
            "trial_schedule": "Synthesis runs, generation order follows persisted iteration IDs",
            "comparison_policy": "Intersection of completed ten-generation problem, dimension, information-mode, and scaffold configurations across all five LLMs and both noise coefficients; each panel uses the same fixed 51 accuracy targets and its matched runs",
            "plan_version": "v5",
            "compact_panels": json.dumps(
                {
                    "(a) Deterministic — σ = 0": {"noise_coefficient": 0.0},
                    "(b) Stochastic — σ = 0.2": {"noise_coefficient": 0.2},
                }
            ),
            "shared_noise_coefficients": "0.0;0.2",
            "model_coverage_by_panel": json.dumps(coverage_by_noise, sort_keys=True),
            "aggregate_groups": "",
            "targets": json.dumps(SYNTHESIS_ACCURACY_TARGETS, separators=(",", ":")),
            "target_set_ids": "fixed-logspace-1e-8-to-1e2-n51",
            "target_sources_by_function": "",
            "evaluation_budget": "",
            "target_rule": "Use 51 fixed log-spaced targets from 1e-8 to 1e2, inclusive, shared across every function, dimension, model, and noise condition. A matched experiment-target pair is attained when the best-so-far finite clean returned-solution gap is <= the target. No initial-candidate normalization, gap floor, or adaptive target construction is used. Failed candidates retain the prior best gap; runs with no successful candidates contribute zero attainment.",
            "axis_scaling": json.dumps({"range_percent": [0, 100], "tick_percent": 20}),
            "sources": json.dumps(
                {
                    "database": "data/db.sqlite3",
                    "statistics_csv": stats_path.name,
                    "candidate_history_csv": history_path.name,
                    "matched_configuration_count": len(results["matched_configurations"]),
                    "matched_configurations": results["matched_configurations"],
                    "matched_experiment_ids": results["matched_experiment_ids"],
                    "requested_functions": SYNTHESIS_FUNCTIONS,
                    "matched_configurations_by_noise": {
                        f"sigma_{noise:g}": len(results["matched_configurations"])
                        for noise in SYNTHESIS_NOISES
                    },
                    "model_ids": SYNTHESIS_MODELS,
                },
                sort_keys=True,
            ),
            "status": "exported",
            "reason": "",
            "path": str((self.output / filename).relative_to(self.root)),
        }
        return manifest_row, results

    def export_synthesis_evolution(self) -> Path:
        """Refresh Figure 09 and its datasets while preserving existing figure files."""
        self.output.mkdir(parents=True, exist_ok=True)
        manifest_path = self.output / "figure_manifest.csv"
        if not manifest_path.is_file():
            raise FileNotFoundError(
                "Run the standard publication export once before adding Figure 09."
            )
        with TemporaryDirectory(prefix=".synthesis-evolution-stage-", dir=self.output) as name:
            stage = Path(name)
            row, _ = self._write_synthesis_evolution(stage, FigureRenderer())
            previous_limit = csv.field_size_limit()
            csv.field_size_limit(max(previous_limit, manifest_path.stat().st_size))
            try:
                with manifest_path.open(encoding="utf-8", newline="") as stream:
                    rows = [
                        current
                        for current in csv.DictReader(stream)
                        if current.get("kind") != "synthesis_evolution"
                    ]
            finally:
                csv.field_size_limit(previous_limit)
            rows.append(row)
            fields = tuple(dict.fromkeys(field for item in rows for field in item))
            staged_manifest = stage / manifest_path.name
            self._write_csv(staged_manifest, fields, rows)
            self._validate_successful_paths(rows, staged_directory=stage)
            for filename in (
                row["filename"],
                "synthesis_evolution_statistics.csv",
                "synthesis_candidate_history.csv",
                manifest_path.name,
            ):
                (stage / filename).replace(self.output / filename)
        self._write_publication_zip()
        return self.output

    def _write_inventory(self, data: PublicationData, discovery: Discovery, output: Path) -> None:
        coverage, inventory, failures = data.inventory_records(discovery)
        metrics = (
            "synthesis_runs",
            "recorded_candidates",
            "selected_champions",
            "eligible_champions",
            "benchmark_trials",
            "successful_executions",
            "terminally_unsuccessful_executions",
            "terminally_unsuccessful_with_progress",
            "terminally_unsuccessful_without_observations",
            "trials_without_valid_observations",
        )
        self._write_csv(output / "experimental_coverage.csv", _CONDITION + metrics, coverage)
        self._write_csv(
            output / "experimental_inventory.csv",
            ("model", *metrics, "terminally_unsuccessful_trials_excluded"),
            inventory,
        )
        self._write_csv(output / "benchmark_failures.csv", _CONDITION + _FAILURE, failures)

    @staticmethod
    def _stable_id(prefix: str, identity: dict) -> str:
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str)
        return f"{prefix}-{hashlib.sha256(encoded.encode()).hexdigest()[:24]}"

    def _write_reproducibility_dataset(
        self,
        data: PublicationData,
        discovery: Discovery,
        output: Path,
    ) -> dict[str, int]:
        """Export validated condition, trial, and unmodified IOH observation records."""
        from shared.domain.bbob import BBOBFunction

        conditions_path = output / "conditions.csv"
        trials_path = output / "benchmark_trials.csv"
        trace_filename = "benchmark_traces.csv"
        traces_path = output / trace_filename
        metadata_path = output / "analysis_metadata.json"
        condition_fields = (
            "condition_id",
            "entity_type",
            "model_id",
            "optimizer_id",
            "model_or_classical_optimizer",
            "problem_id",
            "problem_name",
            "dimension",
            "noise_model",
            "noise_coefficient",
            "information_mode",
            "prompt_scaffold",
            "evaluation_budget",
            "experiment_id",
            "selected_champion_id",
            "selected_champion_name",
            "champion_code_hash",
            "source_provenance_json",
        )
        trial_fields = (
            "condition_id",
            "trial_id",
            "instance_id",
            "seed",
            "execution_status",
            "evaluation_count",
            "trace_point_count",
            "final_recorded_clean_optimality_gap",
            "best_recorded_clean_optimality_gap",
            "returned_solution_gap",
            "true_optimum",
            "runtime_seconds",
            "timeout_seconds",
            "error_type",
            "error_message",
            "failure_reason",
            "trace_available",
            "trace_run_index",
        )

        condition_rows = []
        trial_rows = []
        condition_by_id = {}
        series_by_condition = {}
        for condition in discovery.eligible:
            metadata = condition.metadata
            is_reference = condition.is_reference
            identity = {
                "model": condition.model,
                "problem_id": condition.problem_id,
                "dimension": condition.dimension,
                "noise_model": metadata["noise_model"],
                "noise_coefficient": condition.noise_std,
                "information_mode": condition.mode,
                "prompt_scaffold": condition.strategy,
                "experiment_id": metadata["champion_experiment_id"],
                "iteration_id": metadata["champion_iteration_id"],
                "code_hash": metadata["code_hash"],
            }
            condition_id = self._stable_id("condition", identity)
            if condition_id in condition_by_id:
                raise ValueError(f"Duplicate experimental condition identity: {identity}")
            provenance = {
                "provenance_path": str(metadata["provenance_path"]),
                "trace_paths": [str(path) for path in metadata["trace_paths"]],
                "trace_alignment": {
                    key: metadata.get(key)
                    for key in ("trace_run_indices", "trace_alignment")
                    if key in metadata
                },
                "error_definition": metadata.get("error_definition"),
                "execution_contract": metadata.get("execution_contract"),
                "recorded_timeouts": metadata.get("recorded_timeouts", []),
                "timeout_unknown": metadata.get("has_unknown_timeout"),
            }
            row = {
                "condition_id": condition_id,
                "entity_type": "classical_reference" if is_reference else "generated_optimizer",
                "model_id": "" if is_reference else condition.model,
                "optimizer_id": condition.model if is_reference else "",
                "model_or_classical_optimizer": condition.model,
                "problem_id": condition.problem_id,
                "problem_name": BBOBFunction.get_name(condition.problem_id),
                "dimension": condition.dimension,
                "noise_model": metadata["noise_model"],
                "noise_coefficient": condition.noise_std,
                "information_mode": condition.mode,
                "prompt_scaffold": condition.strategy,
                "evaluation_budget": metadata["budget"],
                "experiment_id": metadata["champion_experiment_id"] or "",
                "selected_champion_id": (
                    f"{metadata['champion_experiment_id']}:{metadata['champion_iteration_id']}"
                    if metadata["champion_experiment_id"] is not None
                    else ""
                ),
                "selected_champion_name": metadata.get("champion_algorithm_name") or "",
                "champion_code_hash": metadata.get("code_hash") or "",
                "source_provenance_json": json.dumps(
                    provenance, sort_keys=True, separators=(",", ":"), default=str
                ),
            }
            condition_rows.append(row)
            condition_by_id[condition_id] = condition
            result = data.load(
                condition.model,
                condition.problem_id,
                condition.dimension,
                condition.noise_std,
                condition.mode,
                condition.strategy,
            )
            outcomes = result.metadata["trial_outcomes"]
            if len(outcomes) != len(SCHEDULE):
                raise ValueError(
                    f"{condition_id}: expected 20 scheduled trials, got {len(outcomes)}"
                )
            identities = [(item["instance_id"], item["seed"]) for item in outcomes]
            if len(set(identities)) != len(identities) or set(identities) != set(SCHEDULE):
                raise ValueError(
                    f"{condition_id}: trial identities do not match the recorded schedule"
                )
            series_by_condition[condition_id] = result
            for outcome in outcomes:
                trial_identity = {
                    "condition_id": condition_id,
                    "instance_id": outcome["instance_id"],
                    "seed": outcome["seed"],
                }
                trial_id = self._stable_id("trial", trial_identity)
                trial_rows.append(
                    {
                        "condition_id": condition_id,
                        "trial_id": trial_id,
                        "instance_id": outcome["instance_id"],
                        "seed": outcome["seed"],
                        "execution_status": outcome["execution_status"],
                        "evaluation_count": outcome["evaluation_count"],
                        "trace_point_count": outcome["trace_point_count"],
                        "final_recorded_clean_optimality_gap": outcome[
                            "final_recorded_clean_optimality_gap"
                        ],
                        "best_recorded_clean_optimality_gap": outcome[
                            "best_recorded_clean_optimality_gap"
                        ],
                        "returned_solution_gap": outcome["returned_solution_gap"],
                        "true_optimum": outcome["true_optimum"],
                        "runtime_seconds": outcome["runtime_seconds"],
                        "timeout_seconds": outcome["timeout_seconds"],
                        "error_type": outcome["error_type"],
                        "error_message": outcome["error_message"],
                        "failure_reason": outcome["failure_reason"],
                        "trace_available": outcome["trace_available"],
                        "trace_run_index": outcome["trace_run_index"],
                    }
                )

        if len({row["condition_id"] for row in condition_rows}) != len(condition_rows):
            raise ValueError("Condition IDs are not unique.")
        trial_ids = [row["trial_id"] for row in trial_rows]
        if len(set(trial_ids)) != len(trial_ids):
            raise ValueError("Trial IDs are not unique.")
        condition_ids = set(condition_by_id)
        if any(row["condition_id"] not in condition_ids for row in trial_rows):
            raise ValueError("A benchmark trial references an unknown condition.")
        self._write_csv(conditions_path, condition_fields, condition_rows)
        self._write_csv(trials_path, trial_fields, trial_rows)

        trace_fields = (
            "condition_id",
            "trial_id",
            "objective_evaluation_index",
            "recorded_clean_optimality_gap",
        )
        trial_id_by_identity = {
            (row["condition_id"], row["instance_id"], row["seed"]): row["trial_id"]
            for row in trial_rows
        }
        condition_id_by_trial = {row["trial_id"]: row["condition_id"] for row in trial_rows}
        known_trial_ids = set(trial_ids)
        source_evaluation_hash = hashlib.sha256()
        source_gap_hash = hashlib.sha256()
        trace_rows = 0
        with traces_path.open("w", encoding="utf-8", newline="") as csv_stream:
            csv_writer = csv.DictWriter(csv_stream, fieldnames=trace_fields)
            csv_writer.writeheader()
            for condition_id, result in series_by_condition.items():
                for outcome, run in zip(
                    result.metadata["trial_outcomes"], result.runs, strict=True
                ):
                    if not run.eval_count:
                        continue
                    evaluations = np.asarray(run.evaluations, dtype="<f8")
                    gaps = np.asarray(run.raw_objectives, dtype="<f8")
                    source_evaluation_hash.update(evaluations.tobytes())
                    source_gap_hash.update(gaps.tobytes())
                    trial_id = trial_id_by_identity[
                        (condition_id, outcome["instance_id"], outcome["seed"])
                    ]
                    csv_writer.writerows(
                        {
                            "condition_id": condition_id,
                            "trial_id": trial_id,
                            "objective_evaluation_index": float(evaluation),
                            "recorded_clean_optimality_gap": float(gap),
                        }
                        for evaluation, gap in zip(evaluations, gaps, strict=True)
                    )
                    trace_rows += len(evaluations)

        exported_evaluation_hash = hashlib.sha256()
        exported_gap_hash = hashlib.sha256()
        observed_trial_counts: dict[str, int] = defaultdict(int)
        exported_rows = 0
        evaluation_values = []
        gap_values = []
        with traces_path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                condition_id = row["condition_id"]
                trial_id = row["trial_id"]
                if trial_id not in known_trial_ids:
                    raise ValueError("Trace CSV references an unknown trial.")
                if condition_id_by_trial[trial_id] != condition_id:
                    raise ValueError("Trace CSV condition and trial references do not match.")
                evaluation = float(row["objective_evaluation_index"])
                gap = float(row["recorded_clean_optimality_gap"])
                if not np.isfinite(evaluation):
                    raise ValueError("Trace CSV contains a nonfinite evaluation index.")
                observed_trial_counts[trial_id] += 1
                evaluation_values.append(evaluation)
                gap_values.append(gap)
                exported_rows += 1
                if len(evaluation_values) == _TRACE_BATCH_ROWS:
                    exported_evaluation_hash.update(
                        np.asarray(evaluation_values, dtype="<f8").tobytes()
                    )
                    exported_gap_hash.update(np.asarray(gap_values, dtype="<f8").tobytes())
                    evaluation_values.clear()
                    gap_values.clear()
        if evaluation_values:
            exported_evaluation_hash.update(np.asarray(evaluation_values, dtype="<f8").tobytes())
            exported_gap_hash.update(np.asarray(gap_values, dtype="<f8").tobytes())

        if exported_rows != trace_rows:
            raise ValueError(f"Trace row count changed: wrote {trace_rows}, read {exported_rows}.")
        if (
            exported_evaluation_hash.digest() != source_evaluation_hash.digest()
            or exported_gap_hash.digest() != source_gap_hash.digest()
        ):
            raise ValueError("Trace read-back changed recorded values or their precision.")
        for row in trial_rows:
            if observed_trial_counts[row["trial_id"]] != row["trace_point_count"]:
                raise ValueError(f"Trace row count mismatch for trial {row['trial_id']}.")

        database_path = self.root / "data/db.sqlite3"
        metadata = {
            "schema_version": _DATASET_SCHEMA_VERSION,
            "source_dataset": {
                "database_path": database_path.relative_to(self.root).as_posix(),
                "eligible_condition_count": len(condition_rows),
                "excluded_provenance_count": len(discovery.excluded),
                "provenance_paths": sorted(
                    str(condition.metadata["provenance_path"]) for condition in discovery.eligible
                ),
                "excluded_provenance": discovery.excluded,
            },
            "schema": {
                "conditions": list(condition_fields),
                "benchmark_trials": list(trial_fields),
                "benchmark_traces": [
                    {"name": field, "type": "string" if index < 2 else "float64"}
                    for index, field in enumerate(trace_fields)
                ],
                "benchmark_traces_format": "CSV",
                "numeric_storage": "IEEE-754 float64; no rounding or downsampling",
            },
            "analysis_methodology": {
                "ecdf_calculation": OBSERVATION_RULE,
                "adaptive_target_generation": TARGET_RULE,
                "target_count": 51,
                "target_arrays_are_selection_specific": True,
                "evaluation_grid": {
                    "points": GRID_POINTS,
                    "minimum_evaluations": 1,
                    "maximum_evaluations": DEFAULT_BUDGET,
                    "spacing": "logarithmic",
                },
                "convergence_calculation": CONVERGENCE_RULE,
                "aggregation": "Equal weighting across functions; do not aggregate raw gaps across functions.",
                "prompt_environment_aggregation": (
                    "Configurations use each model's common function–dimension coverage. Overall "
                    "attainment equally averages dimension-level means, each dimension equally "
                    "averages functions, and function rows equally average available dimensions."
                ),
                "failed_trials": (
                    "Scheduled execution failures remain in benchmark_trials.csv. Failures with "
                    "trace observations retain every observation; zero-observation failures have "
                    "no trace rows and remain represented in trial counts/ECDF denominators."
                ),
                "missing_observations": (
                    "No synthetic observations are added before a trial's first recorded point. "
                    "The last recorded incumbent carries forward after the trace ends."
                ),
                "incomplete_conditions": (
                    "Only conditions accepted by PublicationData discovery are exported; rejected "
                    "provenance artifact details are included in source_dataset.excluded_provenance."
                ),
                "source_values": "Raw validated RunTrace evaluations and raw_objectives from IOH traces.",
            },
            "validation": {
                "condition_ids_unique": True,
                "trial_ids_unique": True,
                "all_trial_condition_references_valid": True,
                "trials_per_condition": len(SCHEDULE),
                "trial_schedule": [list(pair) for pair in SCHEDULE],
                "trace_rows": trace_rows,
                "all_trace_trial_references_valid": True,
                "all_recorded_trace_lengths_match_trial_table": True,
                "trace_readback_matches_float64_source_values": True,
                "source_value_hashes": {
                    "evaluation_index_sha256": source_evaluation_hash.hexdigest(),
                    "recorded_gap_sha256": source_gap_hash.hexdigest(),
                },
            },
            "files": {
                "conditions.csv": {"rows": len(condition_rows)},
                "benchmark_trials.csv": {"rows": len(trial_rows)},
                trace_filename: {"rows": trace_rows},
            },
        }
        metadata_path.write_text(
            json.dumps(metadata, indent=2, sort_keys=True, default=str), encoding="utf-8"
        )
        return {
            "conditions": len(condition_rows),
            "trials": len(trial_rows),
            "trace_rows": trace_rows,
        }

    def export_datasets(self) -> Path:
        """Refresh reusable tabular datasets without rerendering publication figures."""
        self.output.mkdir(parents=True, exist_ok=True)
        data = PublicationData(self.root)
        discovery = data.discover()
        analysis = PublicationAnalysis(DEFAULT_BUDGET)
        filenames = (
            "conditions.csv",
            "benchmark_trials.csv",
            "benchmark_traces.csv",
            "analysis_metadata.json",
            "prompt_environment_statistics.csv",
        )
        with TemporaryDirectory(prefix=".publication-data-stage-", dir=self.output) as stage_name:
            stage = Path(stage_name)
            self._write_prompt_environment_statistics(data, discovery, analysis, stage)
            self._write_reproducibility_dataset(data, discovery, stage)
            for filename in filenames:
                source = stage / filename
                if not source.is_file():
                    raise ValueError(f"Dataset export did not create {filename}.")
            for filename in filenames:
                (stage / filename).replace(self.output / filename)
        return self.output

    @staticmethod
    def _panel_inputs(data: PublicationData, figure: PublicationFigure):
        grouped = {}
        sources = []
        specifications = {}
        for specification in figure.panels:
            if specification.title in grouped:
                raise ValueError(
                    f"Duplicate panel title in {figure.filename}: {specification.title}"
                )
            panels, evidence = data.prepare_figure(specification)
            grouped[specification.title] = panels
            specifications[specification.title] = specification
            sources.extend({**item, "panel": specification.title} for item in evidence)
        if not grouped:
            raise ValueError(f"No eligible panels are available for {figure.filename}")
        return grouped, specifications, sources

    @staticmethod
    def _render_figure(
        figure_spec: PublicationFigure,
        panel_inputs,
        prepared,
        analysis: PublicationAnalysis,
        renderer: FigureRenderer,
    ):
        all_panels = [panel for group in panel_inputs.values() for panel in group]
        aggregates = analysis.aggregate_panels(panel_inputs, prepared)
        PublicationExporter._validate_aggregates(panel_inputs, aggregates, prepared)
        if figure_spec.kind == "aggregate_ecdf":
            y_axis_groups = None
            if figure_spec.filename == "08_high_noise_comparison.png":
                y_axis_groups = {title: title.split(" · ", 1)[0] for title in panel_inputs}
            figure, _ = renderer.build_compact_ecdf(
                panel_inputs,
                prepared,
                aggregates,
                budget=DEFAULT_BUDGET,
                y_axis_groups=y_axis_groups,
            )
            return figure, {}
        if figure_spec.kind == "noise_final":
            figure = renderer.build_condition_sweep(
                aggregates,
                x_prefix="σ",
                x_title="Noise coefficient σ",
                categories=sorted(
                    {item.noise_std for panel in figure_spec.panels for item in panel.series}
                ),
                columns=figure_spec.columns,
            )
            return figure, {}
        if figure_spec.kind == "dimension_final":
            figure = renderer.build_condition_sweep(
                aggregates,
                x_prefix="D",
                x_title="Problem dimension D",
                categories=sorted(
                    {item.dimension for panel in figure_spec.panels for item in panel.series}
                ),
                columns=figure_spec.columns,
            )
            if figure_spec.filename == "05_dimensionality.png":
                noises = {
                    series.noise_std for panel in figure_spec.panels for series in panel.series
                }
                if len(noises) != 1:
                    raise ValueError("The dimensionality figure requires one shared noise setting.")
                figure.update_layout(margin={**figure.layout.margin.to_plotly_json(), "t": 78})
                figure.add_annotation(
                    text=f"σ = {next(iter(noises)):g}",
                    xref="paper",
                    yref="paper",
                    x=0.5,
                    y=1.12,
                    xanchor="center",
                    yanchor="bottom",
                    showarrow=False,
                    font=dict(size=renderer.style.font_size, color=renderer.style.text_color),
                )
            return figure, {}
        if figure_spec.kind in {"convergence_profiles", "high_noise_profiles"}:
            is_landscape_profiles = figure_spec.filename == "03_landscape_convergence.png"
            is_rosenbrock_profiles = figure_spec.filename == "04_high_noise_rosenbrock.png"
            figure, _, _ = renderer.build_profiles(
                all_panels,
                prepared,
                budget=DEFAULT_BUDGET,
                columns=figure_spec.columns,
                center_last=is_landscape_profiles,
                panel_width=300 if is_rosenbrock_profiles else None,
                panel_height=450 if is_rosenbrock_profiles else None,
            )
            return figure, {}
        if figure_spec.kind == "family_bars":
            groups = {
                title: tuple(panel for panel in all_panels if panel.problem_id in functions)
                for title, functions in figure_spec.family_groups
            }
            family_aggregates = analysis.aggregate_panels(groups, prepared)
            PublicationExporter._validate_aggregates(groups, family_aggregates, prepared)
            return renderer.build_family_bars(family_aggregates), {
                title: functions for title, functions in figure_spec.family_groups
            }
        raise ValueError(f"Unsupported publication figure type: {figure_spec.kind}")

    @staticmethod
    def _row_metadata(
        figure: PublicationFigure,
        panel_specs,
        sources: list[dict],
        targets: dict[int, list[float]],
        aggregate_groups: dict[str, tuple[int, ...]],
        target_ids: dict[int, str],
        target_sources: dict[int, list[dict]],
    ) -> dict:
        functions = sorted({problem for panel in figure.panels for problem in panel.problem_ids})
        panels = {
            title: {"functions": specification.problem_ids}
            for title, specification in panel_specs.items()
        }
        model_coverage = {}
        shared_noise = ""
        if figure.filename == "05_dimensionality.png":
            shared_noise = json.dumps(
                sorted({series.noise_std for panel in figure.panels for series in panel.series})
            )
            model_coverage = {
                panel.title: {
                    model: sorted(
                        {series.dimension for series in panel.series if series.model == model}
                    )
                    for model in sorted({series.model for series in panel.series if series.model})
                }
                for panel in figure.panels
            }
        return {
            "group": "publication",
            "figure": Path(figure.filename).stem,
            "filename": figure.filename,
            "kind": figure.kind,
            "purpose": figure.purpose,
            "limitation": "",
            "functions": ";".join(map(str, functions)),
            "budget": DEFAULT_BUDGET,
            "trial_schedule": "Instances 2–21 paired with seeds 44–63",
            "comparison_policy": (
                "matched generated execution constraints"
                if all(panel.strict_timeout for panel in figure.panels)
                else "descriptive; recorded execution constraints may differ"
            ),
            "plan_version": "v5",
            "compact_panels": "" if figure.kind == "family_bars" else json.dumps(panels),
            "shared_noise_coefficients": shared_noise,
            "model_coverage_by_panel": json.dumps(model_coverage, sort_keys=True),
            "aggregate_groups": json.dumps(aggregate_groups),
            "targets": json.dumps(targets),
            "target_set_ids": json.dumps(target_ids, sort_keys=True),
            "target_sources_by_function": json.dumps(target_sources, default=str, sort_keys=True),
            "evaluation_budget": DEFAULT_BUDGET,
            "target_rule": TARGET_RULE + " Aggregate ECDFs weight functions equally.",
            "axis_scaling": "",
            "sources": json.dumps(sources, default=str, sort_keys=True),
        }

    def _write_prompt_environment_statistics(
        self,
        data: PublicationData,
        discovery: Discovery,
        analysis: PublicationAnalysis,
        output: Path,
    ) -> None:
        """Export one matched scaffold/environment comparison with shared targets."""
        from shared.domain.bbob import BBOBFunction

        dimensions = (10, 50)
        noise_std = 0.2
        references = {"cmaes": "CMA-ES", "de": "DE", "pso": "PSO"}
        configuration_lookup = {
            (mode, strategy): label for label, mode, strategy in _PROMPT_ENVIRONMENT_CONFIGURATIONS
        }
        by_model: dict[str, dict[str, dict[tuple[int, int], object]]] = defaultdict(
            lambda: defaultdict(dict)
        )
        reference_conditions: dict[str, dict[tuple[int, int], object]] = defaultdict(dict)

        for condition in discovery.eligible:
            if (
                condition.problem_id not in CORE_PROBLEMS
                or condition.dimension not in dimensions
                or condition.noise_std != noise_std
                or int(condition.metadata.get("budget", -1)) != DEFAULT_BUDGET
            ):
                continue
            pair = (condition.dimension, condition.problem_id)
            if condition.is_reference:
                reference_conditions[condition.model][pair] = condition
            elif "deepseek" not in condition.model.casefold() and (
                label := configuration_lookup.get((condition.mode, condition.strategy))
            ):
                by_model[condition.model][label][pair] = condition

        model_ids = tuple(sorted(by_model))
        available_pairs = {
            model: {
                label: set(by_model[model].get(label, {}))
                for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS
            }
            for model in model_ids
        }
        compared_pairs = {}
        for model in model_ids:
            available_configurations = [pairs for pairs in available_pairs[model].values() if pairs]
            compared_pairs[model] = (
                set.intersection(*available_configurations) if available_configurations else set()
            )

        all_pairs = set().union(
            *(pairs for model_pairs in available_pairs.values() for pairs in model_pairs.values())
        )
        panels_by_dimension: dict[int, list[PublicationPanel]] = defaultdict(list)
        source_by_pair: dict[tuple[int, int], dict[str, dict]] = defaultdict(dict)
        trial_count_by_model_config_pair: dict[tuple[str, str, tuple[int, int]], int] = {}
        series_labels: dict[tuple[str, str], str] = {}

        def add_condition(condition, label: str, *, model_id: str, config: str) -> None:
            pair = (condition.dimension, condition.problem_id)
            result = data.load(
                condition.model,
                condition.problem_id,
                condition.dimension,
                condition.noise_std,
                condition.mode,
                condition.strategy,
            )
            series_labels[model_id, config] = label
            curves_by_label[pair][label] = result.runs
            trial_sources_by_label[pair][label] = (
                result.metadata["provenance_path"],
                result.metadata["trial_schedule"],
            )
            source_by_pair[pair][label] = {
                "model_id": condition.model,
                "model": model_display_name(condition.model)
                if not condition.is_reference
                else references[condition.model],
                "configuration": config,
                "mode": condition.mode,
                "strategy": condition.strategy,
                "dimension": condition.dimension,
                "problem_id": condition.problem_id,
                "noise_std": condition.noise_std,
                "evaluation_budget": result.metadata["budget"],
                "trial_count": len(result.runs),
                "trial_schedule": result.metadata["trial_schedule"],
                "champion_experiment_id": result.metadata["champion_experiment_id"],
                "champion_iteration_id": result.metadata["champion_iteration_id"],
                "code_hash": result.metadata["code_hash"],
                "execution_contract": result.metadata["execution_contract"],
                "timeout_seconds": result.metadata["timeout_seconds"],
                "provenance_path": result.metadata["provenance_path"],
                "trace_paths": result.metadata["trace_paths"],
            }
            if not condition.is_reference:
                trial_count_by_model_config_pair[model_id, config, pair] = len(result.runs)

        curves_by_label: dict[tuple[int, int], dict[str, object]] = defaultdict(dict)
        trial_sources_by_label: dict[tuple[int, int], dict[str, tuple]] = defaultdict(dict)
        for model in model_ids:
            for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS:
                for pair, condition in by_model[model].get(label, {}).items():
                    add_condition(
                        condition,
                        f"{model} · {label}",
                        model_id=model,
                        config=label,
                    )
        for reference_model, reference_label in references.items():
            for pair, condition in reference_conditions.get(reference_model, {}).items():
                if pair in all_pairs:
                    add_condition(
                        condition,
                        reference_label,
                        model_id=reference_model,
                        config=reference_label,
                    )

        for dimension in dimensions:
            for dim, problem in sorted(pair for pair in all_pairs if pair[0] == dimension):
                curves = curves_by_label[dim, problem]
                trial_sources = trial_sources_by_label[dim, problem]
                panels_by_dimension[dimension].append(
                    PublicationPanel(
                        problem,
                        f"{dimension}D · σ={noise_std:g}",
                        curves,
                        noise_std=noise_std,
                        trial_sources=trial_sources,
                    )
                )

        prepared_by_dimension = {
            dimension: analysis.prepare(panels, distinct_series=True)
            for dimension, panels in panels_by_dimension.items()
        }
        target_by_pair = {}
        for dimension, prepared in prepared_by_dimension.items():
            for problem, targets in prepared.targets.items():
                pair = (dimension, problem)
                sources_by_identity = {}
                for label, source in source_by_pair[pair].items():
                    identity = (
                        source["provenance_path"],
                        tuple(tuple(trial) for trial in source["trial_schedule"]),
                    )
                    sources_by_identity[identity] = source
                target_sources = [sources_by_identity[key] for key in sorted(sources_by_identity)]
                target_identity = {
                    "function": problem,
                    "dimension": dimension,
                    "targets": [float(value) for value in targets],
                    "sources": [
                        {
                            "provenance_path": source["provenance_path"],
                            "trial_schedule": source["trial_schedule"],
                        }
                        for source in target_sources
                    ],
                    "rule": TARGET_RULE,
                }
                target_id = (
                    "target-"
                    + hashlib.sha256(
                        json.dumps(
                            target_identity, sort_keys=True, separators=(",", ":"), default=str
                        ).encode()
                    ).hexdigest()[:16]
                )
                target_by_pair[pair] = {
                    "target_set_id": target_id,
                    "targets": [float(value) for value in targets],
                    "sources": target_sources,
                }

        ecdf_by_model_config_pair = defaultdict(dict)
        for model in model_ids:
            for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS:
                for pair in compared_pairs[model] & set(by_model[model].get(label, {})):
                    dimension, problem = pair
                    panel = next(
                        item
                        for item in panels_by_dimension[dimension]
                        if item.problem_id == problem
                    )
                    series_label = series_labels[model, label]
                    ecdf_by_model_config_pair[model, label][pair] = float(
                        prepared_by_dimension[dimension]
                        .statistics_for(panel, series_label)
                        .ecdf[-1]
                    )

        def pair_key(pair: tuple[int, int]) -> str:
            return f"D{pair[0]}_f{pair[1]}"

        def json_value(value) -> str:
            return json.dumps(value, default=str, sort_keys=True, separators=(",", ":"))

        rows = []
        for model in model_ids:
            common = compared_pairs[model]
            if not common:
                continue
            scopes = [("overall", None, None, common)]
            for dimension in sorted({dimension for dimension, _ in common}):
                pairs = {pair for pair in common if pair[0] == dimension}
                scopes.append(("dimension", dimension, None, pairs))
            for problem in sorted({problem for _, problem in common}):
                pairs = {pair for pair in common if pair[1] == problem}
                scopes.append(("function", None, problem, pairs))
            for dimension, problem in sorted(common):
                scopes.append(("function_dimension", dimension, problem, {(dimension, problem)}))

            available_pairs_json = {
                label: [pair_key(pair) for pair in sorted(available_pairs[model][label])]
                for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS
            }
            for scope, dimension, problem, scope_pairs in scopes:
                if scope == "overall":

                    def aggregate(label: str) -> float:
                        dimension_means = [
                            np.mean(
                                [
                                    ecdf_by_model_config_pair[model, label][pair]
                                    for pair in scope_pairs
                                    if pair[0] == current_dimension
                                ]
                            )
                            for current_dimension in sorted(
                                {current_dimension for current_dimension, _ in scope_pairs}
                            )
                        ]
                        return float(np.mean(dimension_means))

                    aggregation_rule = (
                        "Equal mean across dimensions of equal-function means within each dimension"
                    )
                else:

                    def aggregate(label: str) -> float:
                        return float(
                            np.mean(
                                [
                                    ecdf_by_model_config_pair[model, label][pair]
                                    for pair in scope_pairs
                                ]
                            )
                        )

                    aggregation_rule = {
                        "dimension": "Equal mean across matched functions at the selected dimension",
                        "function": "Equal mean across matched dimensions for the selected function",
                        "function_dimension": "Single function–dimension condition",
                    }[scope]

                row = {
                    "model": model_display_name(model),
                    "model_id": model,
                    "statistic_scope": scope,
                    "dimension": dimension if dimension is not None else "",
                    "function_id": problem if problem is not None else "",
                    "function_name": BBOBFunction.get_name(problem) if problem else "",
                    "function_category": BBOBFunction.get_class(problem) if problem else "",
                    "evaluation_budget": DEFAULT_BUDGET,
                    "noise_std": noise_std,
                    "aggregation_rule": aggregation_rule,
                    "matched_function_dimensions": json_value(
                        [pair_key(pair) for pair in sorted(common)]
                    ),
                    "available_function_dimensions_by_configuration": json_value(
                        available_pairs_json
                    ),
                    "targets_by_function_dimension": json_value(
                        {
                            pair_key(pair): target_by_pair[pair]["targets"]
                            for pair in sorted(scope_pairs)
                        }
                    ),
                    "target_set_ids_by_function_dimension": json_value(
                        {
                            pair_key(pair): target_by_pair[pair]["target_set_id"]
                            for pair in sorted(scope_pairs)
                        }
                    ),
                    "target_sources_by_function_dimension": json_value(
                        {
                            pair_key(pair): target_by_pair[pair]["sources"]
                            for pair in sorted(scope_pairs)
                        }
                    ),
                    "trial_counts_by_configuration": json_value(
                        {
                            label: {
                                pair_key(pair): trial_count_by_model_config_pair[model, label, pair]
                                for pair in sorted(scope_pairs)
                                if (model, label, pair) in trial_count_by_model_config_pair
                            }
                            for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS
                        }
                    ),
                    "source_provenance_by_configuration": json_value(
                        {
                            label: {
                                pair_key(pair): source_by_pair[pair].get(
                                    series_labels.get((model, label), "")
                                )
                                for pair in sorted(scope_pairs)
                                if series_labels.get((model, label), "") in source_by_pair[pair]
                            }
                            for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS
                        }
                    ),
                }
                for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS:
                    values = ecdf_by_model_config_pair[model, label]
                    row[label] = (
                        aggregate(label) * 100
                        if scope_pairs and scope_pairs.issubset(values)
                        else "—"
                    )
                rows.append(row)

        configuration_columns = tuple(label for label, _, _ in _PROMPT_ENVIRONMENT_CONFIGURATIONS)
        fields = (
            "model",
            "model_id",
            "statistic_scope",
            "dimension",
            "function_id",
            "function_name",
            "function_category",
            "evaluation_budget",
            "noise_std",
            "aggregation_rule",
            "matched_function_dimensions",
            "available_function_dimensions_by_configuration",
            *configuration_columns,
            "trial_counts_by_configuration",
            "targets_by_function_dimension",
            "target_set_ids_by_function_dimension",
            "target_sources_by_function_dimension",
            "source_provenance_by_configuration",
        )
        self._write_csv(output / "prompt_environment_statistics.csv", fields, rows)

    def _write_condition_statistics(
        self,
        data: PublicationData,
        discovery: Discovery,
        analysis: PublicationAnalysis,
        output: Path,
    ) -> dict[str, dict]:
        """Export final existing metrics for every independently validated condition."""
        rows = []
        target_sets = {}
        from shared.domain.bbob import BBOBFunction

        for condition in discovery.eligible:
            result = data.load(
                condition.model,
                condition.problem_id,
                condition.dimension,
                condition.noise_std,
                condition.mode,
                condition.strategy,
            )
            source = {
                **result.metadata,
                "model": condition.model,
                "problem_id": condition.problem_id,
                "dimension": condition.dimension,
                "noise_std": condition.noise_std,
                "mode": condition.mode,
                "strategy": condition.strategy,
            }
            panel = PublicationPanel(
                condition.problem_id,
                "",
                {condition.model: result.runs},
                noise_std=condition.noise_std,
                trial_sources={
                    condition.model: (
                        str(result.metadata["provenance_path"]),
                        result.metadata["trial_schedule"],
                    )
                },
            )
            targets = analysis.resolve_targets((panel,), distinct_series=True)
            target_ids, target_sources = _target_metadata(targets, [source])
            target_id = target_ids[condition.problem_id]
            target_sets[target_id] = {
                "function_id": condition.problem_id,
                "targets": targets[condition.problem_id],
                "sources": target_sources[condition.problem_id],
                "scope": "single validated experimental condition",
                "target_rule": TARGET_RULE,
            }
            stats = analysis.compute_statistics(result.runs, targets[condition.problem_id])
            if (
                not np.all(np.isfinite(stats.ecdf))
                or np.any((stats.ecdf < 0) | (stats.ecdf > 1))
                or np.any(np.diff(stats.ecdf) < 0)
            ):
                raise ValueError(
                    f"Invalid condition ECDF for {condition.model}/f{condition.problem_id}"
                )
            failures = result.metadata["benchmark_failures"]
            row = {
                "model": condition.model,
                "problem_id": condition.problem_id,
                "function_name": BBOBFunction.get_name(condition.problem_id),
                "dimension": condition.dimension,
                "noise_std": condition.noise_std,
                "information_mode": condition.mode,
                "prompt_scaffold": condition.strategy,
                "trial_count": result.metadata["trial_count"],
                "evaluation_budget": result.metadata["budget"],
                "final_ecdf_attainment": float(stats.ecdf[-1]),
                "target_set_id": target_id,
                "final_median_clean_best_so_far_gap": _numbers(stats.median[-1:])[0],
                "final_q25_clean_best_so_far_gap": _numbers(stats.lower[-1:])[0],
                "final_q75_clean_best_so_far_gap": _numbers(stats.upper[-1:])[0],
                "successful_executions": result.metadata["trial_count"] - len(failures),
                "terminally_unsuccessful_executions": len(failures),
                "terminally_unsuccessful_with_progress": result.metadata[
                    "terminally_unsuccessful_with_progress"
                ],
                "terminally_unsuccessful_without_observations": result.metadata[
                    "terminally_unsuccessful_without_observations"
                ],
                "trials_without_valid_observations": result.metadata[
                    "trials_without_valid_observations"
                ],
                "timeout_seconds": result.metadata["timeout_seconds"],
                "recorded_timeouts": json.dumps(result.metadata["recorded_timeouts"]),
                "execution_contract": result.metadata["execution_contract"] or "unknown",
                "has_unknown_timeout": result.metadata["has_unknown_timeout"],
                "provenance_path": result.metadata["provenance_path"],
            }
            rows.append(row)
        fields = (
            "model",
            "problem_id",
            "function_name",
            "dimension",
            "noise_std",
            "information_mode",
            "prompt_scaffold",
            *_CONDITION_METRICS,
            "provenance_path",
        )
        self._write_csv(output / "experimental_condition_statistics.csv", fields, rows)
        return target_sets

    @staticmethod
    def _validate_curves(prepared_by_name: dict[str, object]) -> None:
        for name, prepared in prepared_by_name.items():
            for (panel_key, solver), stats in prepared._curves.items():
                values = np.asarray(stats.ecdf)
                if not np.all(np.isfinite(values)) or np.any((values < 0) | (values > 1)):
                    raise ValueError(f"ECDF values outside [0,1] in {name}: {solver}")
                if np.any(np.diff(values) < 0):
                    raise ValueError(f"ECDF is not monotone in {name}: {solver}")

    @staticmethod
    def _validate_aggregates(
        panels: dict[str, list], aggregates: dict[str, dict[str, np.ndarray]], prepared
    ) -> None:
        for title, group in panels.items():
            by_function = defaultdict(dict)
            for panel in group:
                for solver in panel.curves:
                    by_function[panel.problem_id][solver] = prepared.statistics_for(
                        panel, solver
                    ).ecdf
            function_ids = tuple(by_function)
            for solver, curve in aggregates[title].items():
                expected = np.mean(
                    [by_function[function][solver] for function in function_ids], axis=0
                )
                if not np.allclose(curve, expected, rtol=0, atol=1e-14):
                    raise ValueError(
                        f"Aggregate ECDF does not equal the equal-function mean: {title}/{solver}"
                    )

    @staticmethod
    def _validate_shared_sources(
        core_names: tuple[str, ...],
        panel_inputs: dict[str, tuple],
        prepared_by_name: dict[str, object],
    ) -> None:
        curves: dict[tuple[str, int], np.ndarray] = {}
        for name in core_names:
            inputs = panel_inputs[name][1]
            prepared = prepared_by_name[name]
            for panels in inputs.values():
                for panel in panels:
                    for solver in panel.curves:
                        source = panel.trial_sources.get(solver)
                        if source is None:
                            continue
                        key = source[0], panel.problem_id
                        values = prepared.statistics_for(panel, solver).ecdf
                        previous = curves.get(key)
                        if previous is not None and not np.array_equal(previous, values):
                            raise ValueError(
                                "The same validated condition has different ECDF values across "
                                f"shared-target figures: {name}, f{panel.problem_id}"
                            )
                        curves[key] = values

    @staticmethod
    def _condition_source_map(discovery: Discovery) -> dict[tuple, object]:
        return {
            (
                condition.model,
                condition.problem_id,
                condition.dimension,
                condition.noise_std,
                condition.mode,
                condition.strategy,
            ): condition
            for condition in discovery.eligible
        }

    def export_all(self) -> Path:
        """Export all publication figures and their numerical evidence package."""
        return self.export_figures()

    def export_figures(self) -> Path:
        """Render, validate, and replace the publication PNG set from saved traces."""
        self.output.mkdir(parents=True, exist_ok=True)
        pio.defaults.mathjax = None
        data = PublicationData(self.root)
        discovery = data.discover()
        analysis = PublicationAnalysis(DEFAULT_BUDGET)
        renderer = FigureRenderer()
        figures = PublicationPlanner(discovery).build()
        expected_names = [figure.filename for figure in figures]
        if len(expected_names) != 8 or len(set(expected_names)) != 8:
            raise ValueError("The publication planner must return exactly eight unique filenames.")
        synthesis_figure_name = "09_synthesis_evolution.png"
        expected_png_names = [*expected_names, synthesis_figure_name]
        figure_inputs = {
            figure.filename: (figure, *self._panel_inputs(data, figure)) for figure in figures
        }
        core_names = tuple(
            name
            for name in (
                "01_overall_effectiveness.png",
                "02_noise_intensity.png",
                "05_dimensionality.png",
                "08_high_noise_comparison.png",
            )
            if name in figure_inputs
        )
        core_panels = [
            panel
            for name in core_names
            for group in figure_inputs[name][1].values()
            for panel in group
        ]
        shared_core_targets = analysis.resolve_targets(core_panels, distinct_series=True)
        full_name = "06_full_suite.png"
        full_panels = [panel for group in figure_inputs[full_name][1].values() for panel in group]
        full_suite_targets = analysis.resolve_targets(full_panels, distinct_series=True)
        prepared_by_name = {}
        target_sources_by_name = {}
        for figure in figures:
            _, grouped, _, sources = figure_inputs[figure.filename]
            panels = [panel for group in grouped.values() for panel in group]
            if figure.filename in core_names:
                targets = shared_core_targets
                source_rows = [source for name in core_names for source in figure_inputs[name][3]]
            elif figure.filename == "07_function_families.png":
                targets = full_suite_targets
                source_rows = figure_inputs[full_name][3]
            else:
                targets = None
                source_rows = sources
            prepared_by_name[figure.filename] = analysis.prepare(
                panels,
                supplied_targets=targets,
                distinct_series=True,
            )
            target_sources_by_name[figure.filename] = source_rows
        self._validate_curves(prepared_by_name)
        self._validate_shared_sources(core_names, figure_inputs, prepared_by_name)
        self._validate_shared_sources(
            (full_name, "07_function_families.png"), figure_inputs, prepared_by_name
        )
        if (
            prepared_by_name[full_name].targets
            != prepared_by_name["07_function_families.png"].targets
        ):
            raise ValueError("Figures 6 and 7 did not reuse the same full-suite target arrays.")

        catalog = {
            "plan_version": "v5",
            "eligible": [
                {
                    **{
                        key: value
                        for key, value in condition.metadata.items()
                        if key not in {"failed_trials", "terminal_failure_count", "trial_outcomes"}
                    },
                    "successful_executions": condition.metadata["trial_count"]
                    - condition.metadata["terminal_failure_count"],
                    "terminally_unsuccessful_executions": condition.metadata[
                        "terminal_failure_count"
                    ],
                    "terminally_unsuccessful_with_progress": condition.metadata[
                        "terminally_unsuccessful_with_progress"
                    ],
                    "terminally_unsuccessful_without_observations": condition.metadata[
                        "terminally_unsuccessful_without_observations"
                    ],
                    "trials_without_valid_observations": condition.metadata[
                        "trials_without_valid_observations"
                    ],
                    "model": condition.model,
                    "problem_id": condition.problem_id,
                    "dimension": condition.dimension,
                    "noise_std": condition.noise_std,
                    "mode": condition.mode,
                    "strategy": condition.strategy,
                    "classical": condition.is_reference,
                }
                for condition in discovery.eligible
            ],
            "excluded": discovery.excluded,
        }

        with TemporaryDirectory(prefix=".publication-stage-", dir=self.output) as stage_name:
            stage = Path(stage_name)
            (stage / "figure_catalog.json").write_text(
                json.dumps(catalog, default=str, indent=2), encoding="utf-8"
            )
            self._write_inventory(data, discovery, stage)
            analysis_rows = []
            for figure_spec in figures:
                _, panel_inputs, panel_specs, sources = figure_inputs[figure_spec.filename]
                prepared = prepared_by_name[figure_spec.filename]
                target_ids, target_sources = _target_metadata(
                    prepared.targets, target_sources_by_name[figure_spec.filename]
                )
                plot, aggregate_groups = self._render_figure(
                    figure_spec, panel_inputs, prepared, analysis, renderer
                )
                details = self._row_metadata(
                    figure_spec,
                    panel_specs,
                    sources,
                    prepared.targets,
                    aggregate_groups,
                    target_ids,
                    target_sources,
                )
                if plot.layout.meta and plot.layout.meta.get("dimension_y_scales"):
                    details["axis_scaling"] = json.dumps(
                        plot.layout.meta["dimension_y_scales"], sort_keys=True
                    )
                destination = stage / figure_spec.filename
                try:
                    self._write_png(plot, destination)
                except (OSError, ValueError, RuntimeError) as error:
                    raise RuntimeError(
                        f"Could not render {figure_spec.filename}: {error}"
                    ) from error
                details.update(
                    status="exported",
                    reason="",
                    path=str((self.output / figure_spec.filename).relative_to(self.root)),
                )
                analysis_rows.append(details)

            if len(analysis_rows) != 8:
                raise ValueError(f"Expected eight figure rows; generated {len(analysis_rows)}.")
            synthesis_manifest_row, synthesis_results = self._write_synthesis_evolution(
                stage, renderer
            )
            manifest_rows = [*analysis_rows, synthesis_manifest_row]
            self._validate_successful_paths(manifest_rows, staged_directory=stage)
            self._write_prompt_environment_statistics(data, discovery, analysis, stage)
            dataset_counts = self._write_reproducibility_dataset(data, discovery, stage)
            condition_target_sets = self._write_condition_statistics(
                data, discovery, analysis, stage
            )
            manifest_path = stage / "figure_manifest.csv"
            fields = tuple(dict.fromkeys(field for row in manifest_rows for field in row))
            self._write_csv(manifest_path, fields, manifest_rows)
            figure_target_sets = {}
            shared_names = {*core_names, full_name, "07_function_families.png"}
            for row in analysis_rows:
                arrays = json.loads(row["targets"])
                ids = json.loads(row["target_set_ids"])
                source_data = json.loads(row["target_sources_by_function"])
                for function, target_id in ids.items():
                    figure_target_sets[target_id] = {
                        "function_id": int(function),
                        "targets": arrays[function],
                        "sources": source_data[function],
                        "scope": "shared figure comparison"
                        if row["filename"] in shared_names
                        else "figure comparison",
                        "target_rule": TARGET_RULE,
                    }
            prompt_statistics = stage / "prompt_environment_statistics.csv"
            previous_csv_limit = csv.field_size_limit()
            csv.field_size_limit(max(previous_csv_limit, prompt_statistics.stat().st_size))
            try:
                with prompt_statistics.open(encoding="utf-8", newline="") as stream:
                    prompt_rows = list(csv.DictReader(stream))
            finally:
                csv.field_size_limit(previous_csv_limit)
            for row in prompt_rows:
                arrays = json.loads(row["targets_by_function_dimension"])
                ids = json.loads(row["target_set_ids_by_function_dimension"])
                sources = json.loads(row["target_sources_by_function_dimension"])
                if not set(arrays).issubset(ids):
                    raise ValueError("Prompt statistics target arrays lack target IDs.")
                for pair, targets in arrays.items():
                    dimension, function = pair.split("_f", maxsplit=1)
                    target_id = ids[pair]
                    entry = {
                        "function_id": int(function),
                        "dimension": int(dimension.removeprefix("D")),
                        "targets": targets,
                        "sources": sources[pair],
                        "scope": (
                            f"unified prompt/environment comparison: {row['statistic_scope']}"
                        ),
                        "target_rule": TARGET_RULE,
                    }
                    existing = figure_target_sets.get(target_id)
                    if existing is not None and any(
                        existing[key] != entry[key]
                        for key in (
                            "function_id",
                            "dimension",
                            "targets",
                            "sources",
                            "target_rule",
                        )
                    ):
                        raise ValueError(f"Conflicting target-set metadata for {target_id}.")
                    if existing is None:
                        figure_target_sets[target_id] = entry
            for row in prompt_rows:
                arrays = json.loads(row["targets_by_function_dimension"])
                ids = json.loads(row["target_set_ids_by_function_dimension"])
                for pair, target_id in ids.items():
                    dimension, function = pair.split("_f", maxsplit=1)
                    registered = figure_target_sets.get(target_id)
                    if (
                        registered is None
                        or registered["function_id"] != int(function)
                        or registered["dimension"] != int(dimension.removeprefix("D"))
                        or pair in arrays
                        and registered["targets"] != arrays[pair]
                    ):
                        raise ValueError(
                            f"Prompt target {target_id} does not resolve to its exact array."
                        )
            self.export_curves(
                manifest_path,
                stage / "figure_curves.json.gz",
                condition_target_sets=condition_target_sets,
                figure_target_sets=figure_target_sets,
            )
            prompt_row_count = len(prompt_rows)
            with (stage / "experimental_condition_statistics.csv").open(
                encoding="utf-8", newline=""
            ) as stream:
                condition_row_count = sum(1 for _ in csv.DictReader(stream))

            report = [
                "# Publication figure report",
                "",
                f"Exported at {datetime.now(UTC).isoformat()}",
                "",
                "Eight benchmark PNG figures and one synthesis-evolution PNG were generated from saved experiment data.",
                f"Validated conditions: {len(discovery.eligible)}.",
                f"Excluded provenance artifacts: {len(discovery.excluded)}.",
                f"Validated terminally unsuccessful executions: {sum(int(item.metadata['terminal_failure_count']) for item in discovery.eligible)}.",
                f"Terminal failures with recorded progress: {sum(int(item.metadata['terminally_unsuccessful_with_progress']) for item in discovery.eligible)}.",
                f"Terminal failures without valid observations: {sum(int(item.metadata['terminally_unsuccessful_without_observations']) for item in discovery.eligible)}.",
                f"Prompt/environment comparison rows: {prompt_row_count}.",
                f"Synthesis evolution: {len(synthesis_results['matched_configurations'])} completed ten-generation matched configurations across {len(SYNTHESIS_MODELS)} models.",
                "Figure 09 shows fixed-accuracy target attainment by generation using one shared 51-target logarithmic grid; completed ten-generation configurations are matched across all five models and both noise conditions, and completed runs without a successful candidate contribute zero until success.",
                f"Reusable raw dataset: {dataset_counts['conditions']} conditions, {dataset_counts['trials']} scheduled trials, and {dataset_counts['trace_rows']} recorded observations.",
                f"Per-condition statistical rows: {condition_row_count}.",
                "Shared adaptive target arrays are reused by Figures 1, 2, 5 and 8; Figures 6 and 7 share a separate full-suite target set.",
                "See figure_catalog.json for per-condition validation and exclusions.",
                "Terminally unsuccessful trials remain in the denominator; recorded progress is retained. The per-condition table uses condition-local adaptive targets; figure-specific shared targets are identified in the manifest and compressed curve export.",
                "Comparisons marked descriptive retain differences or missing execution-constraint metadata.",
                "Classical reference timeouts are not assumed to match generated optimizer timeouts.",
                "",
                OBSERVATION_RULE,
                "",
                CONVERGENCE_RULE,
                "",
                "",
                "## Excluded conditions",
                "",
                *(
                    f"- {item.get('model', 'unknown model')} f{item.get('problem_id', '?')} "
                    f"D={item.get('dimension', '?')} σ={item.get('noise_std', '?')} "
                    f"{item.get('mode', '')} {item.get('strategy', '')}: {item['reason']} "
                    f"(provenance: {item['provenance_path']})"
                    for item in discovery.excluded
                ),
            ]
            (stage / "figure_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
            expected = set(expected_png_names)
            staged_pngs = {path.name for path in stage.glob("*.png")}
            if staged_pngs != expected:
                raise ValueError(f"Staged figure set differs from plan: {staged_pngs ^ expected}")
            for filename in expected_png_names:
                (stage / filename).replace(self.output / filename)

            for row in manifest_rows:
                row["path"] = (self.output / row["filename"]).relative_to(self.root).as_posix()
            self._write_csv(manifest_path, fields, manifest_rows)
            for artifact in stage.iterdir():
                if artifact.is_file():
                    artifact.replace(self.output / artifact.name)

            for stale in self.output.rglob("*"):
                if stale.is_file() and stale.suffix.lower() in {".png", ".pdf"}:
                    if stale.parent != self.output or stale.name not in expected:
                        stale.unlink()
            for directory in sorted(
                (path for path in self.output.rglob("*") if path.is_dir()),
                key=lambda path: len(path.parts),
                reverse=True,
            ):
                try:
                    directory.rmdir()
                except OSError:
                    pass

            self._write_publication_zip()

        return self.output

    def export_curves(
        self,
        manifest: Path | None = None,
        destination: Path | None = None,
        *,
        condition_target_sets: dict[str, dict] | None = None,
        figure_target_sets: dict[str, dict] | None = None,
    ) -> Path:
        """Reconstruct numerical curves from an existing publication manifest."""
        root = self.root
        data = PublicationData(root)
        manifest = (
            manifest or root / "results" / "thesis_figures" / "figure_manifest.csv"
        ).resolve()
        destination = (
            destination if destination is not None else manifest.with_name("figure_curves.json.gz")
        )
        destination = destination.resolve()
        self._reject_thesis_destination(destination)
        if not str(destination).endswith(".json.gz"):
            raise ValueError("The numerical export destination must end in .json.gz.")
        families: dict[tuple[str, str], list[dict]] = defaultdict(list)
        previous_limit = csv.field_size_limit()
        # A grouped figure stores all panel provenance in one field. Its length
        # cannot exceed the size of the UTF-8 manifest.
        csv.field_size_limit(max(previous_limit, manifest.stat().st_size))
        try:
            with manifest.open(encoding="utf-8", newline="") as stream:
                for row in csv.DictReader(stream):
                    if row.get("kind") == "synthesis_evolution":
                        continue
                    if row["status"] == "exported":
                        image = (root / row["path"]).resolve()
                        if not image.is_file() and manifest.parent.name.startswith(
                            ".publication-stage-"
                        ):
                            staged_image = manifest.parent / row["filename"]
                            if staged_image.is_file():
                                image = staged_image.resolve()
                        valid_location = image.is_relative_to(self.output) or (
                            manifest.parent.name.startswith(".publication-stage-")
                            and image.is_relative_to(manifest.parent)
                        )
                        if not valid_location or not image.is_file():
                            raise ValueError(
                                f"Figure listed in manifest is missing or misplaced: {image}"
                            )
                        families[row["group"], row["figure"]].append(row)
        finally:
            csv.field_size_limit(previous_limit)
        if not families:
            raise ValueError(f"No exported figures found in {manifest}")

        loaded = {}
        figures = []
        target_sets = dict(condition_target_sets or {})
        target_sets.update(figure_target_sets or {})
        for (group, slug), rows in families.items():
            reference = rows[0]
            source_json, budget = reference["sources"], int(reference["budget"])
            target_json = {row["targets"] for row in rows if row["targets"]}
            if len(target_json) != 1 or any(
                row["sources"] != source_json or int(row["budget"]) != budget for row in rows
            ):
                raise ValueError(
                    f"Missing or inconsistent saved source/target metadata: {group}/{slug}"
                )
            targets = json.loads(target_json.pop())
            target_set_ids = json.loads(reference.get("target_set_ids") or "{}")
            target_sources = json.loads(reference.get("target_sources_by_function") or "{}")
            active_analysis = PublicationAnalysis(budget)
            grid = active_analysis.grid
            curves = []
            by_panel_and_solver: dict[tuple[str | None, str], list[tuple[dict, np.ndarray]]] = (
                defaultdict(list)
            )
            compact_panels = json.loads(reference.get("compact_panels") or "null")
            for source in json.loads(source_json):
                problem = source["problem_id"]
                key = json.dumps(source, sort_keys=True)
                if key not in loaded:
                    historical = data.load_from_manifest(source)
                    loaded[key] = (historical.runs, historical.metadata["failures"])
                runs, failures = loaded[key]
                array = active_analysis.validate_targets(
                    targets[str(problem)], f"Saved targets for {group}/{slug}/f{problem}"
                )
                stats = active_analysis.compute_statistics(runs, array)
                curves.append(
                    {
                        **source,
                        "target_set_id": target_set_ids.get(str(problem)),
                        "terminal_failures": failures,
                        "execution_summary": {
                            key: source[key]
                            for key in (
                                "trial_count",
                                "successful_executions",
                                "terminally_unsuccessful_executions",
                                "terminally_unsuccessful_with_progress",
                                "terminally_unsuccessful_without_observations",
                                "trials_without_valid_observations",
                            )
                            if key in source
                        },
                        "median_clean_best_so_far_gap": _numbers(stats.median),
                        "q25_clean_best_so_far_gap": _numbers(stats.lower),
                        "q75_clean_best_so_far_gap": _numbers(stats.upper),
                        "ecdf": _numbers(stats.ecdf),
                    }
                )
                by_panel_and_solver[source.get("panel"), source["label"]].append(
                    (source, stats.ecdf)
                )

            aggregated = []
            if any(
                row["kind"] in {"aggregate_ecdf", "noise_final", "dimension_final", "family_bars"}
                for row in rows
            ):
                functions = [int(i) for i in reference["functions"].split(";")]
                groups = json.loads(reference.get("aggregate_groups") or "null")
                for (panel, solver), series in by_panel_and_solver.items():
                    if compact_panels is None:
                        required = functions
                        panel_groups = groups or {"All selected functions": functions}
                    else:
                        required = compact_panels[panel]["functions"]
                        panel_groups = {panel: required}
                    if sorted(source["problem_id"] for source, _ in series) != sorted(required):
                        raise ValueError(
                            f"Unmatched aggregate function coverage for {group}/{slug}/{panel}/{solver}"
                        )
                    by_function = {source["problem_id"]: (source, ecdf) for source, ecdf in series}
                    for name, subset in panel_groups.items():
                        aggregate = active_analysis.aggregate_ecdf(
                            {problem: {solver: by_function[problem][1]} for problem in subset},
                            subset,
                        )[solver]
                        aggregated.append(
                            {
                                "panel": name,
                                "solver": solver,
                                "model": series[0][0]["model"],
                                "mode": series[0][0]["mode"],
                                "strategy": series[0][0]["strategy"],
                                "dimension": series[0][0]["dimension"],
                                "noise_std": series[0][0]["noise_std"],
                                "function_ids": subset,
                                "trial_count": sum(
                                    by_function[problem][0]["trial_count"] for problem in subset
                                ),
                                "trial_counts_by_function": {
                                    problem: by_function[problem][0]["trial_count"]
                                    for problem in subset
                                },
                                "ecdf": _numbers(aggregate),
                                "final_ecdf_attainment": float(aggregate[-1]),
                            }
                        )
            figures.append(
                {
                    "group": group,
                    "figure": slug,
                    "purpose": reference["purpose"],
                    "limitation": reference.get("limitation", ""),
                    "comparison_policy": reference.get("comparison_policy", ""),
                    "panels": compact_panels,
                    "paths_by_kind": {
                        kind: [row["path"] for row in rows if row["kind"] == kind]
                        for kind in sorted({row["kind"] for row in rows})
                    },
                    "evaluation_grid": grid.tolist(),
                    "target_arrays_by_function": targets,
                    "target_set_ids_by_function": target_set_ids,
                    "target_sources_by_function": target_sources,
                    "target_rule": next(row["target_rule"] for row in rows if row["targets"]),
                    "curves": curves,
                    "aggregated_ecdf": aggregated,
                }
            )

        stable_manifest = manifest
        if (
            manifest.name == "figure_manifest.csv"
            and manifest.parent.parent == self.output
            and manifest.parent.name.startswith(".publication-stage-")
        ):
            stable_manifest = self.output / manifest.name
        payload = {
            "manifest": str(stable_manifest.relative_to(root)),
            "experimental_condition_statistics": {
                "path": "experimental_condition_statistics.csv",
                "target_scope": "condition-local adaptive target arrays",
            },
            "target_sets": target_sets,
            "methodology": {
                "observation_and_failures": OBSERVATION_RULE,
                "convergence": CONVERGENCE_RULE,
                "ecdf": (
                    "At each evaluation checkpoint, the fraction of selected trial/target pairs "
                    "whose best recorded clean gap is no greater than the target. Suite and family "
                    "curves average the selected per-function ECDFs with equal function weight."
                ),
                "serialization": (
                    "Numerical gaps are exported before the plot's display floor. Nonfinite states "
                    "are JSON strings: Infinity, -Infinity, or NaN."
                ),
                "historical_scope": (
                    "Reconstructed from the exact selections and target arrays in the saved figure "
                    "manifest. Existing manifests have trace paths and provenance identities but "
                    "do not record IOH trace-content checksums."
                ),
            },
            "figures": figures,
        }
        with NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with gzip.open(temporary, "wt", encoding="utf-8") as stream:
                json.dump(
                    payload, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                )
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    def export_evidence(self) -> None:
        """Write coverage, inventory, and eligible/excluded failure evidence."""
        data = PublicationData(self.root)
        discovery = data.discover()
        self.output.mkdir(parents=True, exist_ok=True)
        self._write_inventory(data, discovery, self.output)
