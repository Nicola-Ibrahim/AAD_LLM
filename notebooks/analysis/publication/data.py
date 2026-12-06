"""Load, validate, align and discover publication benchmark observations."""

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict, deque
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from benchmark.application.select_champions import ChampionSelectionService
from benchmark.domain.benchmark_results import executed_trial_count
from benchmark.domain.services.condition_status import inspect_condition
from benchmark.domain.trial_schedule import matching_trial_indices
from benchmark.domain.vos import RunTrace
from benchmark.infra.io.trace_repository import IOHTraceReader

BUDGET = 100_000
SCHEDULE = tuple((instance, 42 + instance) for instance in range(2, 22))
BASELINES = frozenset({"cmaes", "de", "pso"})


@dataclass(frozen=True, slots=True)
class VerifiedSeries:
    runs: list[RunTrace]
    metadata: dict[str, object]


class TraceAlignmentError(ValueError):
    """Keep terminal and trace evidence available when a condition is excluded."""

    def __init__(self, path: Path, findings: dict[str, object]) -> None:
        self.findings = findings
        super().__init__(f"Missing or extra IOH runs in {path}: {findings}")


class PublicationData:
    """Select exact native champions and align traces with recorded trial identities."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.trace_root = self.root / "results/ioh_traces"
        uri = (self.root / "data/db.sqlite3").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            candidates = pd.read_sql_query(
                """
                SELECT e.llm_name,e.problem_id,e.dim,e.mode,e.noise_std,e.prompt_strategy,
                    e.noise_model,e.id AS experiment_id,i.id AS iteration_id,i.algorithm_name,
                    i.final_error,i.evaluations_used,i.code_path
                FROM experiments e JOIN iterations i ON i.experiment_id=e.id
                WHERE e.status='completed' AND i.final_error IS NOT NULL
                ORDER BY e.llm_name,e.problem_id,e.dim,e.prompt_strategy,e.mode,e.noise_std,i.id
                """,
                db,
            )
        self.noise_models = dict(zip(candidates["iteration_id"], candidates["noise_model"]))
        catalog = ChampionSelectionService.select_candidates(candidates)
        self.champions = {
            (
                c["llm_name"],
                c["problem_id"],
                c["dim"],
                float(c["noise_std"] or 0),
                c["mode"],
                c["prompt_strategy"],
            ): c
            for conditions in catalog.values()
            for c in conditions.values()
        }
        self._loaded: dict[tuple, VerifiedSeries] = {}

    def load(
        self,
        model: str,
        problem_id: int,
        dimension: int,
        noise_std: float,
        mode: str = "explicit",
        strategy: str = "baseline",
    ) -> VerifiedSeries:
        key = (model, problem_id, dimension, noise_std, mode, strategy)
        if key in self._loaded:
            return self._loaded[key]
        try:
            series = self._load(*key)
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            raise ValueError(f"{key}: {error}") from error
        self._loaded[key] = series
        return series

    def _load(
        self,
        model: str,
        problem_id: int,
        dimension: int,
        noise_std: float,
        mode: str,
        strategy: str,
    ) -> VerifiedSeries:
        parent = self.trace_root / f"{dimension}D" / f"std_{noise_std}" / f"f{problem_id}"
        baseline = model in BASELINES
        champion = None
        code_hash = None
        noise_model = "none" if noise_std == 0 else "heteroscedastic"
        if not baseline:
            champion = self.champions.get((model, problem_id, dimension, noise_std, mode, strategy))
            if champion is None:
                raise ValueError("No selected champion")
            code = self.root / champion["code_path"]
            code_hash = hashlib.sha256(
                code.read_text(encoding="utf-8").strip().encode()
            ).hexdigest()
            recorded = self.noise_models[champion["iteration_id"]]
            if noise_std > 0 and recorded != noise_model:
                raise ValueError(
                    f"Synthesis noise model was {recorded!r}, expected {noise_model!r}"
                )

        paths = (
            [parent / model / "provenance.json"]
            if baseline
            else sorted(parent.glob("*/provenance.json"))
        )
        selected = []
        for path in paths:
            if not path.is_file():
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            if baseline:
                identity = record.get("baseline") == model
            else:
                identity = (
                    record.get("model") == model
                    and record.get("mode") in (None, mode)
                    and record.get("strategy") == strategy
                    and record.get("evaluation_kind") == "native"
                    and record.get("experiment_id") == champion["experiment_id"]
                    and record.get("iteration_id") == champion["iteration_id"]
                    and record.get("source_problem_id") == problem_id
                    and record.get("source_noise_std") == noise_std
                )
            if not identity:
                continue
            if (record["problem_id"], record["dim"], record["noise_std"]) != (
                problem_id,
                dimension,
                noise_std,
            ):
                raise ValueError(f"Provenance conditions disagree with {path}")
            if record.get("noise_model", noise_model) != noise_model:
                raise ValueError(f"Unexpected benchmark noise model in {path}")
            status = inspect_condition(
                code_available=True,
                directory_exists=True,
                provenance=record,
                expected_code_hash=code_hash,
                expected_trials=len(SCHEDULE),
                expected_budget=BUDGET,
                trial_schedule=SCHEDULE,
            )
            if status.status != "COMPLETED":
                raise ValueError(f"Ineligible benchmark in {path}: {status.reason}")
            selected.append((path, record))
        if len(selected) != 1:
            raise ValueError(
                f"Expected one eligible provenance file for current selection; found {len(selected)}"
            )
        path, record = selected[0]
        indices = matching_trial_indices(record, SCHEDULE)
        identities = list(zip(record["instance_ids"], record["trial_seeds"]))
        if {identities[i] for i in indices} != set(SCHEDULE):
            raise ValueError(f"Benchmark is missing scheduled terminal trials in {path}")
        if any(
            identities[: executed_trial_count(record)].count(identities[i]) != 1 for i in indices
        ):
            raise ValueError(f"Duplicate selected trial identity in {path}")
        alignment = {}
        runs, source_files = _aligned_runs(
            path.parent, record, set(indices), problem_id, dimension, alignment=alignment
        )
        timeout_values = [
            trial.get("execution_timeout_seconds") for trial in record.get("trial_records", [])
        ]
        timeouts = {timeout_values[i] for i in indices if i < len(timeout_values)}
        if len(timeout_values) <= max(indices) or not timeouts:
            timeouts.add(None)
        top_timeout = record.get("trial_timeout_seconds")
        if top_timeout is not None:
            timeouts.discard(None)
            timeouts.add(top_timeout)
        execution_contract = record.get("candidate_execution_contract")
        if not baseline and not execution_contract:
            raise ValueError(f"Missing candidate execution contract in {path}")
        trial_records = record.get("trial_records", [])
        failures = []
        for i, run in zip(sorted(indices, key=identities.__getitem__), runs, strict=True):
            trial = trial_records[i] if i < len(trial_records) else {}
            if np.isfinite(record["clean_errors"][i]) and not trial.get("error_type"):
                continue
            failures.append(
                {
                    "instance_id": identities[i][0],
                    "seed": identities[i][1],
                    "runtime_seconds": record["runtimes"][i],
                    "timeout_seconds": trial.get("execution_timeout_seconds", top_timeout),
                    "evaluations_completed": record["evaluations_used"][i],
                    "error_type": trial.get("error_type"),
                    "failure_reason": trial.get("error_message")
                    or trial.get("error_type")
                    or "Nonfinite terminal clean error (reason not recorded)",
                    "trace_available": bool(run.eval_count),
                    "recorded_trace_points": run.eval_count,
                }
            )
        metadata = {
            "model": model,
            "problem_id": problem_id,
            "dimension": dimension,
            "noise_std": noise_std,
            "noise_model": noise_model,
            "noise_model_evidence": "recorded"
            if "noise_model" in record
            else "inferred from native runner",
            "mode": mode if not baseline else "reference",
            "mode_evidence": (
                "reference solver"
                if baseline
                else "benchmark provenance"
                if record.get("mode") is not None
                else "current synthesis record matched by experiment ID, iteration ID and code hash"
            ),
            "strategy": strategy if not baseline else "reference",
            "champion_experiment_id": champion["experiment_id"] if champion else None,
            "champion_iteration_id": champion["iteration_id"] if champion else None,
            "code_hash": code_hash,
            "code_path": champion["code_path"] if champion else None,
            "trial_count": len(runs),
            "failed_trials": sum(not len(run.evaluations) for run in runs),
            "terminal_failure_count": len(failures),
            "benchmark_failures": failures,
            "budget": record["budget"],
            "trial_schedule": SCHEDULE,
            "timeout_seconds": sorted(v for v in timeouts if v is not None)[0]
            if len(timeouts) == 1 and None not in timeouts
            else None,
            "recorded_timeouts": sorted(v for v in timeouts if v is not None),
            "has_unknown_timeout": None in timeouts,
            "execution_contract": execution_contract,
            "error_definition": record["error_definition"],
            "provenance_path": str(path.relative_to(self.root)),
            "trace_paths": [str(source.relative_to(self.root)) for source in source_files],
            **alignment,
        }
        return VerifiedSeries(runs, metadata)


def _aligned_runs(
    folder: Path,
    record: dict,
    indices: set[int],
    problem_id: int,
    dimension: int,
    *,
    alignment: dict | None = None,
) -> tuple[list[RunTrace], list[Path]]:
    """Align IOH runs to terminal provenance using trace indices or ordered instances."""
    found: dict[int, RunTrace] = {}
    sources: list[Path] = []
    explicit = {}
    terminal_records = record.get("trial_records", [])
    for i, trial in enumerate(terminal_records):
        trace_index = trial.get("trace_run_index")
        if trace_index is not None:
            if trace_index in explicit:
                raise ValueError(f"Duplicate trace run index in {folder}")
            explicit[trace_index] = i
    by_instance: dict[int, deque[int]] = defaultdict(deque)
    explicit_records = set(explicit.values())
    for i, (instance, used) in enumerate(zip(record["instance_ids"], record["evaluations_used"])):
        if used > 0 and i not in explicit_records and i < executed_trial_count(record):
            by_instance[instance].append(i)
    logged_runs = []
    for metadata_path in sorted(folder.glob("IOHprofiler*.json")):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata["function_id"] != problem_id:
            continue
        for scenario in metadata["scenarios"]:
            if scenario["dimension"] != dimension:
                continue
            dat_path = (folder / scenario["path"]).resolve()
            if not dat_path.is_relative_to(folder.resolve()):
                raise ValueError(f"Unsafe trace path: {dat_path}")
            parsed = IOHTraceReader.parse_dat_file(dat_path)
            logged = [row for row in scenario["runs"] if row["evals"] > 0]
            if len(parsed) != len(logged):
                raise ValueError(f"Trace and IOH run metadata disagree in {dat_path}")
            sources.extend((metadata_path, dat_path))
            logged_runs.extend((info, run, dat_path) for info, run in zip(logged, parsed))
    expected_traces = Counter(
        instance
        for instance, used in zip(
            record["instance_ids"][: executed_trial_count(record)], record["evaluations_used"]
        )
        if used > 0
    )
    observed_traces = Counter(info["instance"] for info, _, _ in logged_runs)
    if explicit and expected_traces != observed_traces:
        # A selected rerun can append complete attempts and persist absolute
        # indices for its current schedule. Only use those recorded indices.
        index_by_trial = {i: j for j, i in explicit.items()}
        selected_traces = {i for i in indices if record["evaluations_used"][i] > 0}
        recoverable = len(sources) == 2 and selected_traces <= explicit_records
        for i in selected_traces:
            trial = terminal_records[i]
            j = index_by_trial.get(i)
            instance = record["instance_ids"][i]
            used = record["evaluations_used"][i]
            recoverable = recoverable and (
                type(j) is int
                and 0 <= j < len(logged_runs)
                and trial.get("instance_id") == instance
                and trial.get("seed") == record["trial_seeds"][i]
                and trial.get("evaluations_used") == used
                and logged_runs[j][0]["instance"] == instance
                and logged_runs[j][0]["evals"] == used
                and len(logged_runs[j][1].evaluations) > 0
                and max(logged_runs[j][1].evaluations) <= used
            )
        if recoverable:
            if alignment is not None:
                alignment["trace_recovery"] = {
                    "ioh_trace_count": len(logged_runs),
                    "selected_trace_indices": {
                        i: index_by_trial[i] for i in sorted(selected_traces)
                    },
                    "policy": "Absolute provenance indices matched to IOH instance and evaluations",
                }
            logged_runs = [
                (j, logged_runs[j]) for j in sorted(index_by_trial[i] for i in selected_traces)
            ]
        else:
            logged_runs = list(enumerate(logged_runs))
        missing_instances = list((expected_traces - observed_traces).elements())
        if not recoverable:
            raise TraceAlignmentError(
                folder,
                {
                    "scheduled_trial_count": len(indices),
                    "provenance_trace_count": expected_traces.total(),
                    "ioh_trace_count": len(logged_runs),
                    "missing_instance_ids": missing_instances,
                    "extra_instance_ids": list((observed_traces - expected_traces).elements()),
                    "missing_scheduled_trials": [
                        [record["instance_ids"][i], record["trial_seeds"][i]]
                        for i in sorted(indices)
                        if record["instance_ids"][i] in missing_instances
                        and record["evaluations_used"][i] > 0
                    ],
                },
            )
    else:
        logged_runs = list(enumerate(logged_runs))
    for j, (info, run, dat_path) in logged_runs:
        instance = info["instance"]
        i = explicit.get(j)
        if i is None:
            candidates = by_instance[instance]
            if not candidates:
                continue
            i = candidates.popleft()
        if i not in indices:
            continue
        if i in found or instance != record["instance_ids"][i]:
            raise ValueError(f"Duplicate or misaligned trial trace in {dat_path}")
        if not np.all(np.isfinite(run.evaluations)) or not np.all(np.isfinite(run.raw_objectives)):
            raise ValueError(f"Nonfinite trace observation in {dat_path}")
        found[i] = run
    for i in indices - found.keys():
        if record["evaluations_used"][i] == 0 and record["clean_errors"][i] == float("inf"):
            found[i] = RunTrace(
                evaluations=np.array([], dtype=float), raw_objectives=np.array([], dtype=float)
            )
    if indices != found.keys():
        missing = [
            (record["instance_ids"][i], record["trial_seeds"][i])
            for i in sorted(indices - found.keys())
        ]
        raise ValueError(f"Missing traces for scheduled trials {missing}")
    ordered = sorted(indices, key=lambda i: record["instance_ids"][i])
    return [found[i] for i in ordered], sources


# Eligibility discovery for the same validated publication data.


@dataclass(frozen=True, slots=True)
class DiscoveredCondition:
    model: str
    problem_id: int
    dimension: int
    noise_std: float
    mode: str
    strategy: str
    metadata: Mapping[str, object]

    @property
    def is_reference(self) -> bool:
        return self.model in BASELINES


@dataclass(frozen=True, slots=True)
class Discovery:
    eligible: tuple[DiscoveredCondition, ...]
    excluded: tuple[dict[str, object], ...]


_ConditionKey = tuple[str, int, int, float, str, str]


def _identity(
    record: dict,
    champion_modes: Mapping[tuple[object, ...], str],
) -> _ConditionKey:
    problem = int(record["problem_id"])
    dimension = int(record["dim"])
    noise = float(record["noise_std"])
    if "baseline" in record:
        baseline = record["baseline"]
        if baseline not in BASELINES:
            raise ValueError(f"Unsupported reference optimizer: {baseline!r}")
        return baseline, problem, dimension, noise, "explicit", baseline

    if record.get("evaluation_kind") != "native":
        raise ValueError("Record is outside the native benchmark scope")
    model = record["model"]
    strategy = record["strategy"]
    champion_identity = (
        model,
        problem,
        dimension,
        noise,
        strategy,
        record.get("experiment_id"),
        record.get("iteration_id"),
    )
    mode = champion_modes.get(champion_identity)
    if mode is None:
        raise ValueError("Benchmark does not identify a current selected champion")
    if record.get("mode") not in (None, mode):
        raise ValueError("Recorded mode disagrees with the selected champion")
    return model, problem, dimension, noise, mode, strategy


def discover_conditions(data: PublicationData) -> Discovery:
    """Inventory saved conditions without changing the publication trial protocol.

    Validation uses the existing publication budget, instance/seed schedule,
    champion checks and trace alignment. Record rejected inputs alongside
    eligible conditions so discovery and comparison scope remain auditable.
    """
    champion_modes = {
        (
            model,
            problem,
            dimension,
            noise,
            strategy,
            champion["experiment_id"],
            champion["iteration_id"],
        ): mode
        for (model, problem, dimension, noise, mode, strategy), champion in data.champions.items()
    }
    candidates: dict[_ConditionKey, list[Path]] = {}
    excluded: list[dict[str, object]] = []
    for path in sorted(data.trace_root.rglob("provenance.json")):
        relative = path.relative_to(data.root).as_posix()
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                raise ValueError("Provenance must be a JSON object")
            key = _identity(record, champion_modes)
        except (OSError, ValueError, KeyError, TypeError) as error:
            excluded.append({"provenance_path": relative, "reason": str(error)})
            continue
        candidates.setdefault(key, []).append(path)

    eligible = []
    for key, paths in sorted(candidates.items()):
        try:
            series = data.load(*key)
        except ValueError as error:
            cause = error.__cause__
            for path in paths:
                record = json.loads(path.read_text(encoding="utf-8"))
                details = {
                    "model": key[0],
                    "problem_id": key[1],
                    "dimension": key[2],
                    "noise_std": key[3],
                    "mode": key[4],
                    "strategy": key[5],
                    "experiment_id": record.get("experiment_id"),
                    "iteration_id": record.get("iteration_id"),
                    "execution_contract": record.get("candidate_execution_contract"),
                    "execution_timeouts": sorted(
                        {
                            timeout
                            for trial in record.get("trial_records", [])
                            if isinstance(trial, dict)
                            and (timeout := trial.get("execution_timeout_seconds")) is not None
                        }
                    ),
                    "provenance_path": path.relative_to(data.root).as_posix(),
                    "reason": str(error),
                }
                if isinstance(cause, TraceAlignmentError):
                    details.update(cause.findings)
                excluded.append(details)
            continue
        eligible.append(DiscoveredCondition(*key, series.metadata))
        for path in paths:
            relative = path.relative_to(data.root).as_posix()
            if relative != series.metadata["provenance_path"]:
                excluded.append(
                    {"provenance_path": relative, "reason": "Not the uniquely validated source"}
                )
    return Discovery(tuple(eligible), tuple(excluded))
