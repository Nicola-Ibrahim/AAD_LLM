"""Read-only coverage rows for the thesis inventory notebook."""

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from itertools import product
from pathlib import Path

import pandas as pd

from benchmark.application.select_champions import ChampionSelectionService
from benchmark.domain.benchmark_results import executed_trial_count
from benchmark.domain.services.condition_status import inspect_condition
from shared.domain.bbob import BBOBFunction

QWEN = (
    "qwen2.5-coder-14b-instruct-q4_k_m.gguf",
    "qwen2.5-coder-32b-instruct-q4_k_m.gguf",
    "gwdg.qwen3-coder-next",
)
LUNA = "openai.gpt-6-luna"
PROBLEMS = (1, 8, 11, 15, 21)
MODES = ("explicit", "implicit")
STRATEGIES = ("baseline", "guided", "thinking", "vectorization")
# The current audit protocol. Historical schedules are also reported directly.
AUDIT_SCHEDULE = tuple((i, i + 42) for i in range(2, 22))
AUDIT_BUDGET = 100_000

Condition = tuple[str, int, int, float, str, str]


def _retained_model(model: str) -> bool:
    return model in (*QWEN, LUNA) or "claude" in model.lower()


def _planned() -> dict[Condition, str]:
    plan = {
        key: "main"
        for key in product(QWEN, PROBLEMS, (2, 10, 50), (0.0, 0.05, 0.1, 0.2), MODES, STRATEGIES)
    }
    plan.update(
        {
            key: "luna"
            for key in product(
                (LUNA,), PROBLEMS, (10, 50), (0.0, 0.2), MODES, ("baseline", "vectorization")
            )
        }
    )
    plan.update(
        {
            key: "qwen3_extended"
            for key in product(
                (QWEN[-1],),
                tuple(i for i in range(1, 25) if i not in PROBLEMS),
                (10,),
                (0.2,),
                MODES,
                ("baseline",),
            )
        }
    )
    return plan


def _key(record: dict) -> Condition:
    return (
        str(record["llm_name"]),
        int(record["problem_id"]),
        int(record["dim"]),
        float(record["noise_std"] or 0),
        str(record["mode"]),
        str(record["prompt_strategy"]),
    )


def _recorded_values(records: list[dict], field: str) -> str:
    values = sorted({str(record[field]) for record in records if record.get(field) is not None})
    if records and any(record.get(field) is None for record in records):
        values.append("unknown")
    return ";".join(values)


def _provenance(
    root: Path, experiments: dict[int, dict]
) -> tuple[dict[Condition, list[tuple[Path, dict]]], list[Path]]:
    records = defaultdict(list)
    invalid = []
    for path in sorted((root / "results/ioh_traces").rglob("provenance.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                raise ValueError("Expected a provenance object")
            model = str(record.get("model", ""))
            if not _retained_model(model) or record.get("evaluation_kind", "native") != "native":
                continue
            problem_id = int(record["problem_id"])
            noise_std = float(record["noise_std"])
            source_problem = record.get("source_problem_id", problem_id)
            source_noise = record.get("source_noise_std", noise_std)
            if source_problem != problem_id or source_noise != noise_std:
                continue
            experiment = experiments.get(record.get("experiment_id"), {})
            mode = record.get("mode") or experiment.get("mode")
            if not mode:
                mode = "implicit" if path.parent.name.endswith("_implicit") else "explicit"
            key = (model, problem_id, int(record["dim"]), noise_std, mode, str(record["strategy"]))
            records[key].append((path, record))
        except (OSError, ValueError, TypeError, KeyError):
            invalid.append(path.relative_to(root))
    return records, invalid


def _benchmark(root: Path, records: list[tuple[Path, dict]], code_hash: str | None) -> dict:
    result = dict(
        benchmark_status="missing",
        benchmark_trials=0,
        benchmark_recorded_trials=0,
        benchmark_budget=None,
        benchmark_trial_signature="",
        benchmark_recorded_trial_signature="",
        benchmark_requested_trial_signature="",
        benchmark_provenance="",
        benchmark_timeout_seconds="",
        benchmark_trace_files=0,
        benchmark_execution_contract="",
        benchmark_error_definition="",
        benchmark_artifacts=len(records),
    )
    if not records:
        return result

    inspected = []
    for path, record in records:
        try:
            status = inspect_condition(
                code_available=bool(code_hash),
                directory_exists=True,
                provenance=record,
                expected_code_hash=code_hash,
                expected_trials=len(AUDIT_SCHEDULE),
                expected_budget=AUDIT_BUDGET,
                trial_schedule=AUDIT_SCHEDULE,
            )
        except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError):
            continue
        inspected.append((path, record, status))
    if not inspected:
        result["benchmark_status"] = "invalid_artifact"
        result["benchmark_provenance"] = ";".join(str(p.relative_to(root)) for p, _ in records)
        return result

    # Each condition contributes at most one artifact. Never add duplicate schedules.
    path, record, status = max(
        inspected,
        key=lambda item: (
            item[2].status == "COMPLETED",
            item[2].reusable_trials,
            item[1].get("code_hash") == code_hash,
            str(item[1].get("evaluated_at") or ""),
            item[2].recorded_trials,
        ),
    )
    identities = sorted(
        {
            (instance, seed)
            for instance, seed in list(
                zip(record.get("instance_ids", []), record.get("trial_seeds", []))
            )[: executed_trial_count(record)]
        }
    )
    scheduled = sorted(set(identities).intersection(AUDIT_SCHEDULE))
    requested = list(
        zip(record.get("requested_instance_ids", []), record.get("requested_trial_seeds", []))
    )
    timeout_values = {
        trial["execution_timeout_seconds"]
        for trial in record.get("trial_records", [])
        if isinstance(trial, dict) and trial.get("execution_timeout_seconds") is not None
    }
    if record.get("trial_timeout_seconds") is not None:
        timeout_values.add(record["trial_timeout_seconds"])
    return result | dict(
        benchmark_status=(
            "complete"
            if status.status == "COMPLETED"
            else "partial"
            if status.reusable_trials
            else status.reason
        ),
        benchmark_trials=status.reusable_trials,
        benchmark_recorded_trials=status.recorded_trials,
        benchmark_budget=record.get("budget"),
        benchmark_trial_signature=json.dumps(scheduled) if status.reusable_trials else "",
        benchmark_recorded_trial_signature=json.dumps(identities) if identities else "",
        benchmark_requested_trial_signature=json.dumps(requested) if requested else "",
        benchmark_provenance=str(path.relative_to(root)),
        benchmark_timeout_seconds=";".join(sorted(map(str, timeout_values))) or "unknown",
        benchmark_trace_files=sum(1 for p in path.parent.rglob("*.dat") if p.is_file()),
        benchmark_execution_contract=record.get("candidate_execution_contract", ""),
        benchmark_error_definition=record.get("error_definition", ""),
    )


def collect_coverage(root: Path) -> list[dict]:
    """Inventory observed and planned conditions without calling any execution workflow."""
    root = root.resolve()
    database = root / "data/db.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        columns = {r["name"] for r in db.execute("pragma table_info(experiments)")}
        seed_expr = "e.synthesis_seed" if "synthesis_seed" in columns else "null"
        experiments = {
            row["id"]: dict(row)
            for row in db.execute(
                f"""
                SELECT e.id,e.llm_name,e.problem_id,e.dim,e.noise_std,e.mode,e.prompt_strategy,
                    e.status,e.budget,e.max_iterations,{seed_expr} AS synthesis_seed,
                    e.instance_id,e.noise_model,COUNT(i.id) AS candidates
                FROM experiments e LEFT JOIN iterations i ON i.experiment_id=e.id
                GROUP BY e.id ORDER BY e.id
                """
            )
            if _retained_model(row["llm_name"])
        }
        candidate_rows = pd.read_sql_query(
            """
            SELECT e.llm_name,e.problem_id,e.dim,e.mode,e.noise_std,e.prompt_strategy,
                e.id AS experiment_id,i.id AS iteration_id,i.algorithm_name,
                i.final_error,i.evaluations_used,i.code_path
            FROM experiments e JOIN iterations i ON i.experiment_id=e.id
            WHERE e.status='completed' AND i.final_error IS NOT NULL
            ORDER BY e.llm_name,e.problem_id,e.dim,e.prompt_strategy,e.mode,e.noise_std,i.id
            """,
            db,
        )
    catalog = ChampionSelectionService.select_candidates(
        candidate_rows[candidate_rows["experiment_id"].isin(experiments)]
    )
    champions = {
        _key(champion): champion
        for conditions in catalog.values()
        for champion in conditions.values()
    }
    histories = defaultdict(list)
    for experiment in experiments.values():
        histories[_key(experiment)].append(experiment)
    traces, malformed = _provenance(root, experiments)
    if malformed:
        print(
            f"Skipped {len(malformed)} malformed/unreadable provenance files. Examples: "
            + ", ".join(map(str, malformed[:5]))
        )
    plan = _planned()
    rows = []
    for condition in sorted(set(plan) | histories.keys() | traces.keys()):
        model, problem, dim, noise, mode, strategy = condition
        group = histories[condition]
        completed = sum(record["status"] == "completed" for record in group)
        full_history = sum(
            record["status"] == "completed"
            and record["max_iterations"] is not None
            and record["candidates"] == record["max_iterations"]
            for record in group
        )
        champion = champions.get(condition, {})
        code = root / champion["code_path"] if champion else None
        code_hash = (
            hashlib.sha256(code.read_text(encoding="utf-8").strip().encode()).hexdigest()
            if code is not None and code.is_file()
            else None
        )
        benchmark = _benchmark(root, traces[condition], code_hash)
        if not champion:
            benchmark["benchmark_status"] = "missing_champion"
        elif not traces[condition] and not code_hash:
            benchmark["benchmark_status"] = "missing_code"
        function = BBOBFunction.from_id(problem)
        rows.append(
            dict(
                model=model,
                problem_id=problem,
                function_name=function.function_name if function else "unknown",
                dimension=dim,
                noise_std=noise,
                mode=mode,
                strategy=strategy,
                study_scope=plan.get(condition, "observed_only"),
                synthesis_status=(
                    "complete" if full_history else "incomplete" if group else "missing"
                ),
                synthesis_runs=len(group),
                completed_synthesis_runs=completed,
                incomplete_synthesis_runs=len(group) - full_history,
                full_history_synthesis_runs=full_history,
                synthesis_status_counts=json.dumps(
                    Counter(r["status"] for r in group), sort_keys=True
                ),
                generated_candidates=sum(record["candidates"] for record in group),
                experiment_ids=";".join(str(record["id"]) for record in group),
                synthesis_budgets=_recorded_values(group, "budget"),
                generation_limits=_recorded_values(group, "max_iterations"),
                synthesis_seeds=_recorded_values(group, "synthesis_seed"),
                synthesis_instance_ids=_recorded_values(group, "instance_id"),
                noise_models=_recorded_values(group, "noise_model"),
                champion_experiment_id=champion.get("experiment_id"),
                champion_iteration_id=champion.get("iteration_id"),
                champion_code_available=bool(code_hash),
                **benchmark,
            )
        )
    return rows
