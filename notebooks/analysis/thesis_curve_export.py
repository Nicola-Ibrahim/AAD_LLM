"""Export the numerical curves of the saved thesis figure selections."""

import csv
import gzip
import json
import math
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from notebooks.analysis.thesis_figure_data import _aligned_runs
from notebooks.analysis.thesis_figure_render import CONVERGENCE_RULE

from benchmark.domain.services.ecdf import EcdfConvergenceEngine
from benchmark.domain.trial_schedule import matching_trial_indices

OBSERVATION_RULE = (
    "Target attainment uses clean gaps at recorded IOH trace observations. It does not "
    "replay every objective query or use the separate noisy observation samples. At each "
    "grid point, the engine takes the minimum recorded gap through that point. Before "
    "the first observation the incumbent is +Infinity. The last recorded incumbent "
    "carries forward after the trace ends, including for timeouts and terminal failures. "
    "Executed trials that failed before recording any observations stay in the denominator "
    "with +Infinity throughout. Terminal failures with observations retain those observations. "
    "Missing required traces fail export unless they represent documented zero-evaluation "
    "failures. Unexecuted trials do not fill the required schedule."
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


def _load_runs(root: Path, source: dict) -> tuple[list, list[dict]]:
    path = (root / source["provenance_path"]).resolve()
    if not path.is_relative_to(root / "results" / "ioh_traces"):
        raise ValueError(f"Unexpected provenance path: {path}")
    record = json.loads(path.read_text(encoding="utf-8"))
    for key, expected in {
        "problem_id": source["problem_id"],
        "dim": source["dimension"],
        "noise_std": source["noise_std"],
        "budget": source["budget"],
        "error_definition": source["error_definition"],
    }.items():
        if record.get(key) != expected:
            raise ValueError(f"Recorded {key} changed since figure export: {path}")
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
        raise ValueError(f"Recorded solver identity changed since figure export: {path}")
    if not source["classical"] and record.get("mode") not in (None, source["mode"]):
        raise ValueError(f"Recorded prompt mode changed since figure export: {path}")
    schedule = tuple(tuple(pair) for pair in source["trial_schedule"])
    indices = matching_trial_indices(record, schedule)
    by_identity = {(record["instance_ids"][i], record["trial_seeds"][i]): i for i in indices}
    if set(by_identity) != set(schedule) or len(indices) != source["trial_count"]:
        raise ValueError(f"Recorded schedules changed since figure export: {path}")
    runs, paths = _aligned_runs(
        path.parent, record, set(indices), source["problem_id"], source["dimension"]
    )
    if {str(p.relative_to(root)) for p in paths} != set(source["trace_paths"]):
        raise ValueError(f"Trace paths changed since figure export: {path}")

    trial_records = record.get("trial_records", [])
    failures = []
    for instance, seed in sorted(by_identity):
        index = by_identity[instance, seed]
        trial = trial_records[index] if index < len(trial_records) else {}
        if math.isfinite(record["clean_errors"][index]) and not trial.get("error_type"):
            continue
        failures.append(
            {
                "instance_id": instance,
                "seed": seed,
                "evaluations_used": record["evaluations_used"][index],
                "error_type": trial.get("error_type"),
                "error_message": trial.get("error_message"),
                "recorded_trace_points": len(
                    runs[sorted(by_identity).index((instance, seed))].evaluations
                ),
            }
        )
    if len(failures) != source["terminal_failure_count"]:
        raise ValueError(f"Terminal failure count changed since figure export: {path}")
    return runs, failures


def export_thesis_curves(
    root: Path, destination: Path | None = None, *, manifest: Path | None = None
) -> Path:
    """Recompute the saved figure selections and write only the numerical data."""
    root = root.resolve()
    manifest = (manifest or root / "results" / "thesis_figures" / "figure_manifest.csv").resolve()
    destination = (
        destination if destination is not None else manifest.with_name("figure_curves.json.gz")
    )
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
                if row["status"] == "exported":
                    image = (root / row["path"]).resolve()
                    if not image.is_relative_to(manifest.parent) or not image.is_file():
                        raise ValueError(
                            f"Figure listed in manifest is missing or misplaced: {image}"
                        )
                    families[row["group"], row["figure"]].append(row)
    finally:
        csv.field_size_limit(previous_limit)
    if not families:
        raise ValueError(f"No exported figures found in {manifest}")

    engine = EcdfConvergenceEngine()
    loaded = {}
    figures = []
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
        grid = np.geomspace(1, budget, 300)
        curves = []
        by_panel_and_solver: dict[tuple[str | None, str], list[tuple[dict, np.ndarray]]] = (
            defaultdict(list)
        )
        compact_panels = json.loads(reference.get("compact_panels") or "null")
        for source in json.loads(source_json):
            problem = source["problem_id"]
            key = json.dumps(source, sort_keys=True)
            if key not in loaded:
                loaded[key] = _load_runs(root, source)
            runs, failures = loaded[key]
            array = np.asarray(targets[str(problem)], dtype=float)
            if array.ndim != 1 or not array.size or not np.all(np.isfinite(array) & (array > 0)):
                raise ValueError(f"Invalid saved ECDF target array for {group}/{slug}/f{problem}")
            with np.errstate(invalid="ignore"):
                median, q25, q75, ecdf = engine.compute_trajectory_and_ecdf(runs, grid, array)
            curves.append(
                {
                    **source,
                    "terminal_failures": failures,
                    "median_clean_best_so_far_gap": _numbers(median),
                    "q25_clean_best_so_far_gap": _numbers(q25),
                    "q75_clean_best_so_far_gap": _numbers(q75),
                    "ecdf": _numbers(ecdf),
                }
            )
            by_panel_and_solver[source.get("panel"), source["label"]].append((source, ecdf))

        aggregated = []
        if any(row["kind"] == "aggregate_ecdf" for row in rows):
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
                    aggregate = np.mean([by_function[problem][1] for problem in subset], axis=0)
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
                "target_rule": next(row["target_rule"] for row in rows if row["targets"]),
                "curves": curves,
                "aggregated_ecdf": aggregated,
            }
        )

    payload = {
        "manifest": str(manifest.relative_to(root)),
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
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination
