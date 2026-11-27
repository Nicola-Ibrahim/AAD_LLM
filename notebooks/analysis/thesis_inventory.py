"""Export an inventory from saved study records without executing experiments."""

import csv
import json
from collections import defaultdict
from datetime import datetime
from itertools import combinations
from pathlib import Path
from zoneinfo import ZoneInfo

from notebooks.analysis.thesis_inventory_figures import collect_visualizations
from notebooks.analysis.thesis_inventory_protocol import collect_protocol
from notebooks.analysis.thesis_inventory_records import collect_coverage

AXES = {
    "model": "Different LLMs",
    "strategy": "Prompt strategies",
    "mode": "Explicit vs implicit",
    "dimension": "Dimensions 2D, 10D, 50D",
    "noise_std": "Noise levels",
}
CONDITION = ("model", "problem_id", "dimension", "noise_std", "mode", "strategy")


def matched_comparisons(coverage: list[dict], figures: list[dict]) -> list[dict]:
    """List pairs with the same conditions except for the comparison axis."""
    pairs = []
    targets = defaultdict(set)
    for figure in figures:
        if figure["profile_mode"] in {"explicit", "implicit"}:
            key = tuple(
                figure[field] for field in ("model_id", "dimension", "noise_std", "profile_mode")
            )
            targets[key].update(json.loads(figure["target_fingerprints"]))
    for axis, description in AXES.items():
        groups = defaultdict(list)
        fixed = tuple(field for field in CONDITION if field != axis)
        for row in coverage:
            groups[tuple(row[field] for field in fixed)].append(row)
        for key, rows in groups.items():
            for left, right in combinations(rows, 2):
                if left[axis] == right[axis]:
                    continue
                complete = all(r["benchmark_status"].lower() == "complete" for r in (left, right))
                matching = complete and all(
                    left[field] not in (None, "", "unknown") and left[field] == right[field]
                    for field in (
                        "benchmark_budget",
                        "benchmark_trial_signature",
                        "benchmark_timeout_seconds",
                        "benchmark_execution_contract",
                        "benchmark_error_definition",
                    )
                )
                left_targets, right_targets = (
                    targets[
                        tuple(row[field] for field in ("model", "dimension", "noise_std", "mode"))
                    ]
                    for row in (left, right)
                )
                shared_targets = left_targets & right_targets
                pairs.append(
                    {
                        "comparison": description,
                        **{field: dict(zip(fixed, key)).get(field, "") for field in CONDITION},
                        "left": left[axis],
                        "right": right[axis],
                        "left_benchmark_status": left["benchmark_status"],
                        "right_benchmark_status": right["benchmark_status"],
                        "left_champion": left["champion_experiment_id"],
                        "right_champion": right["champion_experiment_id"],
                        "left_budget": left["benchmark_budget"],
                        "right_budget": right["benchmark_budget"],
                        "left_trial_signature": left["benchmark_trial_signature"],
                        "right_trial_signature": right["benchmark_trial_signature"],
                        "shared_candidate_target_hashes": json.dumps(sorted(shared_targets)),
                        "saved_target_evidence": (
                            "Candidate snapshots share targets; PNG source unverified"
                            if shared_targets
                            else "Candidate snapshots differ"
                            if left_targets and right_targets
                            else "Saved target evidence unavailable"
                        ),
                        "status": "matched"
                        if matching
                        else "protocol mismatch or unknown"
                        if complete
                        else "benchmark gap",
                        "ecdf_targets": (
                            "Require common targets for cross-noise comparison"
                            if axis == "noise_std"
                            else "Use a shared saved target array or one common analysis"
                        ),
                    }
                )
    return pairs


def write_csv(path: Path, rows: list[dict]) -> None:
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", encoding="utf-8", newline="") as stream:
        if fields:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


def export_inventory(root: Path) -> Path:
    """Write one dated export containing the study inventory and its source tables."""
    coverage = collect_coverage(root)
    figures = collect_visualizations(root)
    comparisons = matched_comparisons(coverage, figures)
    protocol = collect_protocol(root)
    stamp = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d_%H%M%S_%f")
    destination = root / "results" / "reports" / "thesis_inventory" / stamp

    overview = [
        "# Experimental inventory",
        "",
        f"Snapshot time (Europe/Berlin): {stamp}",
        "",
        "The inventory uses the current study database and benchmark artifacts. "
        "DeepSeek-Coder-V2-Lite is outside the retained study. Dimensions 2, 10 and 50 "
        "are separate from the recorded noise standard deviations.",
        "",
        "| Model | Synthesis runs | Full generation histories | Incomplete histories | Saved candidates | "
        "Distinct observed conditions | Missing conditions | Selected champions | "
        "Independently benchmarked champions | Matching benchmark trials |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    models = sorted({row["model"] for row in coverage})
    for model in models:
        rows = [row for row in coverage if row["model"] == model]
        values = (
            sum(r["synthesis_runs"] for r in rows),
            sum(r["full_history_synthesis_runs"] for r in rows),
            sum(r["incomplete_synthesis_runs"] for r in rows),
            sum(r["generated_candidates"] for r in rows),
            sum(bool(r["synthesis_runs"]) for r in rows),
            sum(not r["synthesis_runs"] for r in rows),
            sum(bool(r["champion_experiment_id"]) for r in rows),
            sum(r["benchmark_status"].lower() == "complete" for r in rows),
            sum(r["benchmark_trials"] for r in rows),
        )
        overview.append("| " + " | ".join(map(str, (model, *values))) + " |")
    if not any("claude" in model.lower() for model in models):
        overview.extend(["", "No Claude synthesis records were found in the retained database."])
    overview.extend(["", "## Observed synthesis settings", ""])
    for model in models:
        observed = [r for r in coverage if r["model"] == model and r["synthesis_runs"]]
        if not observed:
            continue
        overview.extend([f"### {model}", ""])
        for field, label in (
            ("dimension", "Dimensions"),
            ("noise_std", "Noise standard deviations"),
            ("mode", "Environment-information modes"),
            ("strategy", "Prompt strategies"),
        ):
            values = ", ".join(map(str, sorted({r[field] for r in observed})))
            overview.append(f"- {label}: {values}")
        functions = {(r["problem_id"], r["function_name"]) for r in observed}
        overview.append(
            "- Functions: " + ", ".join(f"f{i} {name}" for i, name in sorted(functions))
        )
        overview.append("")
    overview.extend(
        [
            "",
            "Candidate counts describe the current database. Earlier generations replaced in place "
            "are outside these totals. Benchmark trial counts use the current champion's matching schedule; "
        "the coverage CSV also reports stored trial counts. Benchmark completion is based on terminal "
        "provenance. The presence of trace files does not establish that each individual curve is eligible.",
            "",
            "## Qwen3 extended suite",
            "",
            "| Mode | Functions with synthesis records | Selected champions | Complete benchmarks |",
            "|---|---|---|---|",
        ]
    )
    for mode in ("explicit", "implicit"):
        rows = sorted(
            (
                r
                for r in coverage
                if r["model"] == "gwdg.qwen3-coder-next"
                and (r["dimension"], r["noise_std"], r["mode"], r["strategy"])
                == (10, 0.2, mode, "baseline")
            ),
            key=lambda r: r["problem_id"],
        )
        columns = [
            ", ".join(f"f{r['problem_id']}" for r in rows if predicate(r)) or "None"
            for predicate in (
                lambda r: r["synthesis_runs"],
                lambda r: r["champion_experiment_id"],
                lambda r: r["benchmark_status"].lower() == "complete",
            )
        ]
        overview.append("| " + " | ".join([mode, *columns]) + " |")
    overview.extend(
        [
            "",
            "## Reading the CSVs",
            "",
            "- **experimental_coverage.csv** records one row per model, problem, dimension, noise, mode, and strategy.",
            "- **matched_comparisons.csv** lists comparison pairs and flags incomplete coverage or unverified benchmark compatibility. "
            "Use the common completed conditions for an aggregate comparison. Match ECDF target arrays separately.",
            "- **visualization_inventory.csv** indexes existing files. Use the recorded attribution and target evidence "
            "before comparing exported curves.",
            "",
            protocol,
        ]
    )
    destination.mkdir(parents=True, exist_ok=False)
    write_csv(destination / "experimental_coverage.csv", coverage)
    write_csv(destination / "matched_comparisons.csv", comparisons)
    write_csv(destination / "visualization_inventory.csv", figures)
    (destination / "experimental_inventory.md").write_text(
        "\n".join(overview) + "\n", encoding="utf-8"
    )
    return destination
