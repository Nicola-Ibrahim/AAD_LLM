"""Export coverage and failure evidence alongside the publication figures."""

import csv
import json
import math
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from notebooks.analysis.thesis_discovery import Discovery
from notebooks.analysis.thesis_figure_data import PublicationData

from benchmark.domain.benchmark_results import executed_trial_count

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


def _write(path: Path, fields: tuple[str, ...], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _failure_rows(root: Path, discovery: Discovery) -> list[dict]:
    eligible = {item.metadata["provenance_path"]: item for item in discovery.eligible}
    sources = set(eligible) | {item["provenance_path"] for item in discovery.excluded}
    rows = []
    for source in sorted(sources):
        try:
            record = json.loads((root / source).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or "model" not in record:
            continue
        if record.get("evaluation_kind") != "native" or "deepseek" in record["model"].lower():
            continue
        condition = eligible.get(source)
        trials = record.get("trial_records") or []
        runtimes = record.get("runtimes") or []
        terminal_count = executed_trial_count(record)
        for i, error in enumerate((record.get("clean_errors") or [])[:terminal_count]):
            trial = trials[i] if i < len(trials) and isinstance(trials[i], dict) else {}
            if not trial.get("error_type") and (
                not isinstance(error, (int, float)) or math.isfinite(error)
            ):
                continue
            identities = record.get("instance_ids") or []
            seeds = record.get("trial_seeds") or []
            if i >= min(len(identities), len(seeds)):
                continue
            if condition and [identities[i], seeds[i]] not in [
                list(pair) for pair in condition.metadata["trial_schedule"]
            ]:
                continue
            evaluations = record.get("evaluations_used") or []
            evals = evaluations[i] if i < len(evaluations) else None
            rows.append(
                dict(
                    model=record["model"],
                    problem_id=record.get("problem_id"),
                    dimension=record.get("dim"),
                    noise_std=record.get("noise_std"),
                    mode=condition.mode if condition else record.get("mode"),
                    strategy=record.get("strategy"),
                    champion_experiment_id=record.get("experiment_id"),
                    champion_iteration_id=record.get("iteration_id"),
                    algorithm_name=record.get("algorithm_name"),
                    instance_id=identities[i],
                    seed=seeds[i],
                    runtime_seconds=runtimes[i] if i < len(runtimes) else None,
                    timeout_seconds=trial.get(
                        "execution_timeout_seconds", record.get("trial_timeout_seconds")
                    ),
                    evaluations_used=evals,
                    error_type=trial.get("error_type"),
                    error_message=trial.get("error_message") or "Nonfinite terminal clean error",
                    trace_availability=(
                        "none (zero evaluations)"
                        if evals == 0
                        else "validated"
                        if condition
                        else "unverified (excluded condition)"
                    ),
                    eligible_condition=condition is not None,
                    provenance_path=source,
                )
            )
    return rows


def export_figure_inventory(data: PublicationData, discovery: Discovery, output: Path) -> None:
    """Count recorded synthesis and publication-eligible native benchmark trials."""
    database = (data.root / "data/db.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True)) as db:
        coverage = db.execute(
            """
            SELECT llm_name, problem_id, dim, COALESCE(noise_std, 0), mode, prompt_strategy,
                   COUNT(DISTINCT experiments.id), COUNT(iterations.id)
            FROM experiments LEFT JOIN iterations ON iterations.experiment_id = experiments.id
            GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 4, 5, 6
            """
        ).fetchall()
    eligible = {
        tuple(getattr(item, field) for field in _CONDITION): item.metadata
        for item in discovery.eligible
        if not item.is_reference
    }
    counts: dict[str, Counter] = {}
    rows = []
    for *key, runs, candidates in coverage:
        model = key[0]
        if not model or "deepseek" in model.lower():
            continue
        bucket = counts.setdefault(model, Counter())
        condition = tuple(key)
        metadata = eligible.get(condition, {})
        values = dict(
            synthesis_runs=runs,
            recorded_candidates=candidates,
            selected_champions=int(condition in data.champions),
            eligible_champions=int(bool(metadata)),
            benchmark_trials=metadata.get("trial_count", 0),
            failed_trials=metadata.get("terminal_failure_count", 0),
        )
        bucket.update(values)
        rows.append(dict(zip(_CONDITION, key)) | values)
    metrics = (
        "synthesis_runs",
        "recorded_candidates",
        "selected_champions",
        "eligible_champions",
        "benchmark_trials",
        "failed_trials",
    )
    failures = _failure_rows(data.root, discovery)
    for row in failures:
        if not row["eligible_condition"] and row["model"] in counts:
            counts[row["model"]]["failed_trials_excluded"] += 1
    _write(output / "experimental_coverage.csv", _CONDITION + metrics, rows)
    _write(
        output / "experimental_inventory.csv",
        ("model", *metrics, "failed_trials_excluded"),
        [
            {"model": model, "failed_trials_excluded": 0, **counts[model]}
            for model in sorted(counts)
        ],
    )
    _write(
        output / "benchmark_failures.csv",
        _CONDITION + _FAILURE,
        failures,
    )
