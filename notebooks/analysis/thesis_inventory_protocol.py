"""Read recorded protocol metadata for the thesis inventory."""

import json
import sqlite3
import tomllib
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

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
