"""Export protocol and coverage inventories from saved study records."""

import csv
import hashlib
import json
import sqlite3
import tomllib
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from itertools import combinations, product
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from notebooks.analysis.inventory.visualizations import collect_visualizations

from benchmark.application.select_champions import ChampionSelectionService
from benchmark.domain.benchmark_results import executed_trial_count
from benchmark.domain.services.condition_status import inspect_condition
from shared.domain.bbob import BBOBFunction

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


MODELS = (
    "qwen2.5-coder-14b-instruct-q4_k_m.gguf",
    "qwen2.5-coder-32b-instruct-q4_k_m.gguf",
    "gwdg.qwen3-coder-next",
    "openai.gpt-6-luna",
)


def _retained(model: str) -> bool:
    return model in MODELS or "claude" in model.casefold()


def _signature(values: object) -> str:
    if not isinstance(values, list) or not values:
        return "unrecorded"
    if all(type(value) is int for value in values) and values == list(
        range(values[0], values[0] + len(values))
    ):
        return f"{values[0]}–{values[-1]}" if len(values) > 1 else str(values[0])
    return str(values)


def _synthesis_protocol(root: Path) -> list[str]:
    uri = (root / "data/db.sqlite3").resolve().as_uri()
    with closing(sqlite3.connect(f"{uri}?mode=ro", uri=True)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(experiments)")}
        seed = "synthesis_seed" if "synthesis_seed" in columns else "NULL"
        rows = db.execute(
            f"""
            SELECT llm_name, budget, max_iterations, instance_id, {seed}, noise_model, COUNT(*)
            FROM experiments GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 4, 5, 6
            """
        ).fetchall()
    return [
        "| Model ID | Budget | Generation limit | BBOB instance | Synthesis seed | Noise model | Rows |",
        "|---|---:|---:|---:|---:|---|---:|",
        *(
            "| " + " | ".join("unrecorded" if value is None else str(value) for value in row) + " |"
            for row in rows
            if _retained(row[0])
        ),
    ]


def _benchmark_protocol(root: Path) -> list[str]:
    records = Counter()
    timeouts: dict[str, Counter] = defaultdict(Counter)
    invalid = 0
    for path in sorted((root / "results/ioh_traces").rglob("provenance.json")):
        try:
            record = json.loads(path.read_text())
            if not isinstance(record, dict):
                raise ValueError("Expected object")
        except (OSError, UnicodeError, ValueError):
            invalid += 1
            continue
        model = record.get("model", "")
        baseline = record.get("baseline")
        if not isinstance(model, str) or (not baseline and not _retained(model)):
            continue
        kind = record.get("evaluation_kind") or ("baseline" if baseline else "unrecorded")
        if kind not in {"native", "baseline", "unrecorded"}:
            continue
        model = str(baseline or model)
        budget = record.get("budget")
        schema = record.get("evaluation_schema_version")
        points = record.get("observation_trace_points")
        records[
            (
                model,
                str(kind),
                str(budget),
                str(schema),
                str(points),
                _signature(record.get("instance_ids")),
                _signature(record.get("trial_seeds")),
                _signature(record.get("requested_instance_ids")),
                _signature(record.get("requested_trial_seeds")),
            )
        ] += 1
        trials = record.get("trial_records") or []
        recorded = record.get("n_runs")
        for trial in trials:
            value = trial.get("execution_timeout_seconds") if isinstance(trial, dict) else None
            timeouts[model]["unrecorded" if value is None else str(value)] += 1
        if type(recorded) is int and recorded > len(trials):
            timeouts[model]["unrecorded"] += recorded - len(trials)
    return [
        "This protocol table groups saved provenance files, including older or stale records. "
        "Condition coverage and independent trial counts use the separate eligibility checks.",
        "",
        "| Model or baseline | Kind | Budget | Schema | Observation points | Saved instances | "
        "Saved seeds | Requested instances | Requested seeds | Files |",
        "|---|---|---:|---:|---:|---|---|---|---|---:|",
        *("| " + " | ".join(key) + f" | {count} |" for key, count in sorted(records.items())),
        "",
        f"Unreadable provenance files in the trace tree: {invalid}.",
        "",
        "Persisted trial timeout values by model (seconds followed by counts of recorded trials):",
        "",
        *(
            f"- `{model}`: "
            + ", ".join(f"{value} ({count})" for value, count in sorted(by_value.items()))
            for model, by_value in sorted(timeouts.items())
        ),
    ]


def _local_configuration(root: Path) -> list[str]:
    path = root / "configs/llms.toml"
    if not path.is_file():
        return ["The local model catalog is unavailable."]
    with path.open("rb") as stream:
        catalog = tomllib.load(stream)
    return [
        f"- `{entry['file']}`: catalog repository `{entry['repo']}`, artifact `{entry['file']}`."
        for entry in catalog.get("Qwen", {}).get("llms", [])
        if entry.get("file") in MODELS
    ]


def collect_protocol(root: Path) -> str:
    """Summarize recorded and present-day protocol evidence without running experiments."""
    return "\n".join(
        [
            "## Reproducibility",
            "",
            "### Synthesis settings recorded in SQLite",
            "",
            *_synthesis_protocol(root),
            "",
            "The database stores the evaluation budget and generation limit, not the candidate timeout "
            "or the inference request settings. The synthesis seed controls the scientific problem "
            "stream and does not establish an inference seed. The current synthesis notebook sets "
            "a 30-second candidate timeout; historical per-run values are unverified.",
            "",
            "### Model and inference evidence",
            "",
            *_local_configuration(root),
            "- The current client routes `gwdg.qwen3-coder-next` and `openai.gpt-6-luna` through "
            "the UPB gateway when that provider is selected. In that configuration it omits temperature "
            "for these IDs by default. Effective gateway sampling defaults, model revision, context "
            "limit, top-p, max output tokens and inference seed are not established by the study rows.",
            "- A GGUF filename identifies the listed quantization artifact. Historical local server "
            "generation settings, context size, hardware, runtime version and effective sampling are "
            "not attributable to every synthesis run. For Claude records, the exact recorded ID "
            "can be reported but inference configuration requires independent evidence.",
            "- The current local launcher uses llama-cpp-python, with a configurable context size "
            "defaulting to 8,192 tokens. CPU threads and GPU layer offload depend on launcher "
            "settings and detected hardware; these are not captured in the synthesis database.",
            "",
            "### Benchmark protocol from saved provenance",
            "",
            *_benchmark_protocol(root),
            "",
            "The current benchmark notebook requests 20 trials, first instance 2, seed base 42 and "
            "a 30-second timeout. The trial schedule pairs instance `i` with seed `42 + i` "
            "for that configuration. Stored instance and seed arrays are the historical evidence; "
            "unrecorded timeouts cannot be recovered from elapsed runtime.",
            "The current benchmark reports the clean optimality gap, "
            "`max(0, best_clean_objective − true_optimum)`. The noisy objective observations "
            "are the values available to the optimizer.",
            "",
            "### Noise and ECDF construction in the current implementation",
            "",
            "- Heteroscedastic noise draws an observed value from a Gaussian with mean "
            "`f(x)` and standard deviation `σ × |f(x) − f*|`. At σ = 0 the objective is "
            "unchanged. Homoscedastic additive noise, if recorded, uses σ times the mean absolute gap "
            "from the landscape calibration samples, and AWGN uses constant standard deviation σ.",
            "- Explicit noisy prompts describe stochasticity and instruct the model to account for "
            "it. Implicit prompts disclose repeat evaluations can vary without specifying the source "
            "or size. Neither mode template discloses numerical σ.",
            "- The profile use case computes a 300-point logarithmic evaluation grid from 1 through "
            "the configured budget and creates one adaptive target array per noise level per analysis. "
            "The default array has 51 logarithmically spaced targets. For each trace it collects the "
            "smallest positive finite error and its first positive finite error. The lower bound is "
            "the minimum of the trace minima floored at 1e-8 for clean cases, or the fifth percentile "
            "of those minima floored at 1e-3 for noisy cases. The upper bound is the median of first "
            "positive errors clipped to [1e2, 1e4]. Empty or degenerate ranges fall back to "
            "[1e-8, 1e2] for clean cases or [1e-2, 1e3] for noisy cases.",
            "- Best-so-far errors carry forward to each grid point. Convergence shows the median "
            "and interquartile range across trials. The ECDF counts the fraction of trial–target "
            "pairs attained at or before each grid point.",
            "- Targets are shared across curves at a given noise level within one calculation. "
            "A change in noise, filters, input traces or snapshot can change the targets, so "
            "cross-export equivalence requires comparing the saved target arrays.",
            "",
        ]
    )


QWEN = (
    "qwen2.5-coder-14b-instruct-q4_k_m.gguf",
    "qwen2.5-coder-32b-instruct-q4_k_m.gguf",
    "gwdg.qwen3-coder-next",
)
LUNA = "openai.gpt-6-luna"
RETAINED_MODEL_ALIASES = frozenset({"gpt-6-luna", "upb--gwdg.qwen3-coder-next"})
PROBLEMS = (1, 8, 11, 15, 21)
MODES = ("explicit", "implicit")
STRATEGIES = ("baseline", "guided", "thinking", "vectorization")
# The current audit protocol. Historical schedules are also reported directly.
AUDIT_SCHEDULE = tuple((i, i + 42) for i in range(2, 22))
AUDIT_BUDGET = 100_000

Condition = tuple[str, int, int, float, str, str]


def _retained_model(model: str) -> bool:
    return model in (*QWEN, LUNA, *RETAINED_MODEL_ALIASES) or "claude" in model.lower()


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
