"""Load, validate, align and discover publication benchmark observations."""

import hashlib
import json
import math
import sqlite3
from collections import Counter, defaultdict, deque
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from notebooks.analysis.publication.analysis import DEFAULT_BUDGET

from benchmark.application.select_champions import ChampionSelectionService
from benchmark.domain.benchmark_results import executed_trial_count
from benchmark.domain.services.condition_status import inspect_condition
from benchmark.domain.trial_schedule import matching_trial_indices
from benchmark.domain.vos import RunTrace
from benchmark.infra.io.trace_repository import IOHTraceReader

SCHEDULE = tuple((instance, 42 + instance) for instance in range(2, 22))
BASELINES = frozenset({"cmaes", "de", "pso"})
_ConditionKey = tuple[str, int, int, float, str, str]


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
        self._trace_root = self.root / "results/ioh_traces"
        self._champions: dict[tuple, dict] = {}
        self._noise_models: dict[object, object] = {}
        self._champions_loaded = False
        self._loaded: dict[tuple, VerifiedSeries] = {}

    def _load_champions(self) -> None:
        if self._champions_loaded:
            return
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
        self._noise_models = dict(zip(candidates["iteration_id"], candidates["noise_model"]))
        catalog = ChampionSelectionService.select_candidates(candidates)
        self._champions = {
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
        self._champions_loaded = True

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

    def discover(self) -> "Discovery":
        """Validate saved provenance and return eligible and excluded conditions."""
        self._load_champions()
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
            for (
                model,
                problem,
                dimension,
                noise,
                mode,
                strategy,
            ), champion in self._champions.items()
        }
        candidates: dict[_ConditionKey, list[Path]] = {}
        excluded: list[dict[str, object]] = []
        for path in sorted(self._trace_root.rglob("provenance.json")):
            relative = path.relative_to(self.root).as_posix()
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict):
                    raise ValueError("Provenance must be a JSON object")
                key = self._identity(record, champion_modes)
            except (OSError, ValueError, KeyError, TypeError) as error:
                excluded.append({"provenance_path": relative, "reason": str(error)})
                continue
            candidates.setdefault(key, []).append(path)

        eligible = []
        for key, paths in sorted(candidates.items()):
            try:
                series = self.load(*key)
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
                        "provenance_path": path.relative_to(self.root).as_posix(),
                        "reason": str(error),
                    }
                    if isinstance(cause, TraceAlignmentError):
                        details.update(cause.findings)
                    excluded.append(details)
                continue
            eligible.append(DiscoveredCondition(*key, series.metadata))
            for path in paths:
                relative = path.relative_to(self.root).as_posix()
                if relative != series.metadata["provenance_path"]:
                    excluded.append(
                        {"provenance_path": relative, "reason": "Not the uniquely validated source"}
                    )
        return Discovery(tuple(eligible), tuple(excluded))

    def load_from_manifest(self, source: Mapping[str, object]) -> VerifiedSeries:
        """Reconstruct the exact recorded champion and trials selected by a manifest row."""
        path = (self.root / str(source["provenance_path"])).resolve()
        if not path.is_relative_to(self._trace_root):
            raise ValueError(f"Unexpected provenance path: {path}")
        record = json.loads(path.read_text(encoding="utf-8"))
        expected = {
            "problem_id": source["problem_id"],
            "dim": source["dimension"],
            "noise_std": source["noise_std"],
            "budget": source["budget"],
            "error_definition": source["error_definition"],
        }
        if any(record.get(key) != value for key, value in expected.items()):
            raise ValueError(f"Recorded benchmark settings changed since export: {path}")
        identity = (
            {"baseline": source["model"]}
            if source["classical"]
            else {
                "model": source["model"],
                "strategy": source["strategy"],
                "experiment_id": source["champion_experiment_id"],
                "iteration_id": source["champion_iteration_id"],
                "code_hash": source["code_hash"],
            }
        )
        if any(record.get(key) != value for key, value in identity.items()):
            raise ValueError(f"Recorded solver identity changed since export: {path}")
        if not source["classical"] and record.get("mode") not in (None, source["mode"]):
            raise ValueError(f"Recorded prompt mode changed since export: {path}")
        schedule = tuple(tuple(pair) for pair in source["trial_schedule"])
        indices = set(matching_trial_indices(record, schedule))
        by_identity = {
            (record["instance_ids"][index], record["trial_seeds"][index]): index
            for index in indices
        }
        if set(by_identity) != set(schedule) or len(indices) != source["trial_count"]:
            raise ValueError(f"Recorded schedules changed since export: {path}")
        runs, paths = self._aligned_runs(
            path.parent, record, indices, source["problem_id"], source["dimension"]
        )
        trace_paths = {str(item.relative_to(self.root)) for item in paths}
        if trace_paths != set(source["trace_paths"]):
            raise ValueError(f"Trace paths changed since export: {path}")

        trial_records = record.get("trial_records", [])
        failures = []
        ordered_trials = sorted(by_identity)
        for offset, (instance, seed) in enumerate(ordered_trials):
            index = by_identity[instance, seed]
            trial = trial_records[index] if index < len(trial_records) else {}
            if np.isfinite(record["clean_errors"][index]) and not trial.get("error_type"):
                continue
            failures.append(
                {
                    "instance_id": instance,
                    "seed": seed,
                    "evaluations_used": record["evaluations_used"][index],
                    "error_type": trial.get("error_type"),
                    "error_message": trial.get("error_message"),
                    "recorded_trace_points": len(runs[offset].evaluations),
                }
            )
        expected_failures = source.get(
            "terminally_unsuccessful_executions", source.get("terminal_failure_count")
        )
        if len(failures) != expected_failures:
            raise ValueError(f"Terminal failure count changed since export: {path}")
        return VerifiedSeries(runs, {"manifest_source": dict(source), "failures": failures})

    def get_inventory(self) -> list[tuple]:
        """Return recorded synthesis coverage grouped by model and condition."""
        uri = (self.root / "data/db.sqlite3").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return db.execute(
                """
                SELECT llm_name, problem_id, dim, COALESCE(noise_std, 0), mode,
                       prompt_strategy, COUNT(DISTINCT experiments.id), COUNT(iterations.id)
                FROM experiments LEFT JOIN iterations ON iterations.experiment_id = experiments.id
                GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 4, 5, 6
                """
            ).fetchall()

    def inventory_records(
        self, discovery: "Discovery"
    ) -> tuple[list[dict], list[dict], list[dict]]:
        """Prepare coverage, model totals, and failure records for artifact serialization."""
        condition_fields = ("model", "problem_id", "dimension", "noise_std", "mode", "strategy")
        eligible = {
            tuple(getattr(item, field) for field in condition_fields): item.metadata
            for item in discovery.eligible
            if not item.is_reference
        }
        counts: dict[str, Counter] = {}
        coverage_rows = []
        for *key, runs, candidates in self.get_inventory():
            model = key[0]
            if not model or "deepseek" in model.lower():
                continue
            bucket = counts.setdefault(model, Counter())
            condition = tuple(key)
            metadata = eligible.get(condition, {})
            trial_count = int(metadata.get("trial_count", 0))
            terminal = int(metadata.get("terminal_failure_count", 0))
            values = dict(
                synthesis_runs=runs,
                recorded_candidates=candidates,
                selected_champions=int(self.has_selected_champion(condition)),
                eligible_champions=int(bool(metadata)),
                benchmark_trials=trial_count,
                successful_executions=max(0, trial_count - terminal),
                terminally_unsuccessful_executions=terminal,
                terminally_unsuccessful_with_progress=int(
                    metadata.get("terminally_unsuccessful_with_progress", 0)
                ),
                terminally_unsuccessful_without_observations=int(
                    metadata.get("terminally_unsuccessful_without_observations", 0)
                ),
                trials_without_valid_observations=int(
                    metadata.get("trials_without_valid_observations", 0)
                ),
            )
            bucket.update(values)
            coverage_rows.append(dict(zip(condition_fields, key)) | values)
        failures = self.get_failures(discovery)
        for row in failures:
            if not row["eligible_condition"] and row["model"] in counts:
                counts[row["model"]]["terminally_unsuccessful_trials_excluded"] += 1
        inventory_rows = [
            {"model": model, "terminally_unsuccessful_trials_excluded": 0, **counts[model]}
            for model in sorted(counts)
        ]
        return coverage_rows, inventory_rows, failures

    def has_selected_champion(self, condition: tuple) -> bool:
        """Check whether current champion selection includes one synthesis condition."""
        self._load_champions()
        return condition in self._champions

    def prepare_figure(self, spec):
        """Load a planned selection and return its panels with validated provenance evidence."""
        from notebooks.analysis.publication.analysis import PublicationPanel

        panels = []
        evidence = []
        for problem in spec.problem_ids:
            settings = defaultdict(dict)
            trial_sources = defaultdict(dict)
            for item in spec.series:
                result = self.load(
                    item.model or item.strategy,
                    problem,
                    item.dimension,
                    item.noise_std,
                    item.mode or "explicit",
                    item.strategy,
                )
                settings[item.dimension, item.noise_std][item.label] = result.runs
                trial_sources[item.dimension, item.noise_std][item.label] = (
                    result.metadata["provenance_path"],
                    result.metadata["trial_schedule"],
                )
                evidence.append(
                    {
                        **{
                            key: value
                            for key, value in result.metadata.items()
                            if key
                            not in {"failed_trials", "terminal_failure_count", "trial_outcomes"}
                        },
                        "successful_executions": result.metadata["trial_count"]
                        - result.metadata["terminal_failure_count"],
                        "terminally_unsuccessful_executions": result.metadata[
                            "terminal_failure_count"
                        ],
                        "terminally_unsuccessful_with_progress": result.metadata[
                            "terminally_unsuccessful_with_progress"
                        ],
                        "terminally_unsuccessful_without_observations": result.metadata[
                            "terminally_unsuccessful_without_observations"
                        ],
                        "trials_without_valid_observations": result.metadata[
                            "trials_without_valid_observations"
                        ],
                        "label": item.label,
                        "model": item.model or item.strategy,
                        "problem_id": problem,
                        "dimension": item.dimension,
                        "noise_std": item.noise_std,
                        "mode": item.mode,
                        "strategy": item.strategy,
                        "trial_count": len(result.runs),
                        "classical": item.model is None,
                    }
                )
            for (dimension, noise), curves in settings.items():
                label = f"{dimension}D · σ={noise:g}" if len(settings) > 1 else ""
                panels.append(
                    PublicationPanel(
                        problem,
                        label,
                        curves,
                        noise_std=noise,
                        trial_sources=trial_sources[dimension, noise],
                        panel_title=spec.title if spec.title else None,
                    )
                )

        if spec.strict_timeout:
            for classical in (False, True):
                records = [item for item in evidence if item["classical"] == classical]
                contracts = {item.get("execution_contract") for item in records}
                timeouts = {item.get("timeout_seconds") for item in records}
                if (
                    len(contracts - {None, "", "unknown"}) > 1
                    or len(timeouts - {None, "", "unknown"}) > 1
                ):
                    raise ValueError(
                        "Selected traces have conflicting recorded execution constraints."
                    )
                if not classical and (
                    len(contracts) != 1
                    or len(timeouts) != 1
                    or contracts & {None, "", "unknown"}
                    or timeouts & {None, "", "unknown"}
                ):
                    raise ValueError(
                        "A generated champion lacks matching recorded execution constraints."
                    )
        return panels, evidence

    def get_failures(self, discovery: "Discovery") -> list[dict]:
        """Return terminal failures, preserving eligible and excluded condition scope."""
        eligible = {item.metadata["provenance_path"]: item for item in discovery.eligible}
        sources = set(eligible) | {item["provenance_path"] for item in discovery.excluded}
        rows = []
        for source in sorted(sources):
            try:
                record = json.loads((self.root / source).read_text(encoding="utf-8"))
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
                        error_message=trial.get("error_message")
                        or "Nonfinite terminal clean error",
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

    @staticmethod
    def _identity(
        record: dict, champion_modes: Mapping[tuple[object, ...], str]
    ) -> "_ConditionKey":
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
        identity = (
            model,
            problem,
            dimension,
            noise,
            strategy,
            record.get("experiment_id"),
            record.get("iteration_id"),
        )
        mode = champion_modes.get(identity)
        if mode is None:
            raise ValueError("Benchmark does not identify a current selected champion")
        if record.get("mode") not in (None, mode):
            raise ValueError("Recorded mode disagrees with the selected champion")
        return model, problem, dimension, noise, mode, strategy

    def _aligned_runs(
        self,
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
        for i, (instance, used) in enumerate(
            zip(record["instance_ids"], record["evaluations_used"])
        ):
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
            if not np.all(np.isfinite(run.evaluations)) or not np.all(
                np.isfinite(run.raw_objectives)
            ):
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

    def _load(
        self,
        model: str,
        problem_id: int,
        dimension: int,
        noise_std: float,
        mode: str,
        strategy: str,
    ) -> VerifiedSeries:
        parent = self._trace_root / f"{dimension}D" / f"std_{noise_std}" / f"f{problem_id}"
        baseline = model in BASELINES
        champion = None
        code_hash = None
        noise_model = "none" if noise_std == 0 else "heteroscedastic"
        if not baseline:
            self._load_champions()
            champion = self._champions.get(
                (model, problem_id, dimension, noise_std, mode, strategy)
            )
            if champion is None:
                raise ValueError("No selected champion")
            code = self.root / champion["code_path"]
            code_hash = hashlib.sha256(
                code.read_text(encoding="utf-8").strip().encode()
            ).hexdigest()
            recorded = self._noise_models[champion["iteration_id"]]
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
                expected_budget=DEFAULT_BUDGET,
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
        runs, source_files = self._aligned_runs(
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
        true_optima = record.get("true_optima")
        if true_optima is None:
            true_optima = [None] * len(record["clean_errors"])
        if len(true_optima) != len(record["clean_errors"]):
            raise ValueError(f"Recorded true-optimum values do not align with trials in {path}")
        failures = []
        trial_outcomes = []
        for i, run in zip(sorted(indices, key=identities.__getitem__), runs, strict=True):
            trial = trial_records[i] if i < len(trial_records) else {}
            returned_gap = float(record["clean_errors"][i])
            error_type = trial.get("error_type")
            completed = np.isfinite(returned_gap) and not error_type
            failure_reason = (
                None
                if completed
                else trial.get("error_message")
                or error_type
                or "Nonfinite terminal clean error (reason not recorded)"
            )
            trial_outcomes.append(
                {
                    "instance_id": identities[i][0],
                    "seed": identities[i][1],
                    "execution_status": "completed" if completed else "failed",
                    "evaluation_count": record["evaluations_used"][i],
                    "trace_point_count": run.eval_count,
                    "final_recorded_clean_optimality_gap": (
                        run.final_value if run.eval_count else None
                    ),
                    "best_recorded_clean_optimality_gap": (
                        run.best_value if run.eval_count else None
                    ),
                    "returned_solution_gap": returned_gap,
                    "true_optimum": true_optima[i],
                    "runtime_seconds": record["runtimes"][i],
                    "timeout_seconds": trial.get("execution_timeout_seconds", top_timeout),
                    "error_type": error_type,
                    "error_message": trial.get("error_message"),
                    "failure_reason": failure_reason,
                    "trace_run_index": trial.get("trace_run_index"),
                    "trace_available": bool(run.eval_count),
                }
            )
            if completed:
                continue
            failures.append(
                {
                    "instance_id": identities[i][0],
                    "seed": identities[i][1],
                    "runtime_seconds": record["runtimes"][i],
                    "timeout_seconds": trial.get("execution_timeout_seconds", top_timeout),
                    "evaluations_completed": record["evaluations_used"][i],
                    "error_type": error_type,
                    "failure_reason": failure_reason,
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
            "champion_algorithm_name": champion["algorithm_name"] if champion else None,
            "code_hash": code_hash,
            "code_path": champion["code_path"] if champion else None,
            "trial_count": len(runs),
            "failed_trials": sum(not len(run.evaluations) for run in runs),
            "trials_without_valid_observations": sum(not run.eval_count for run in runs),
            "terminal_failure_count": len(failures),
            "terminally_unsuccessful_with_progress": sum(
                bool(failure["trace_available"]) for failure in failures
            ),
            "terminally_unsuccessful_without_observations": sum(
                not bool(failure["trace_available"]) for failure in failures
            ),
            "benchmark_failures": failures,
            "trial_outcomes": trial_outcomes,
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
