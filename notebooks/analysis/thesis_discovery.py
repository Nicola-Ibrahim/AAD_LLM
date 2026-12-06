"""Discover eligible thesis figure series from recorded native benchmarks."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from notebooks.analysis.thesis_figure_data import BASELINES, PublicationData, TraceAlignmentError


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
