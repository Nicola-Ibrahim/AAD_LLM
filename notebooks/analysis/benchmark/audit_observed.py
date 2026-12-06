"""Read saved benchmark provenance for the audit coverage map."""

from pathlib import Path

import pandas as pd

from benchmark.infra.io.trace_repository import IOHTraceReader


def load_observed_benchmarks(trace_root: Path) -> pd.DataFrame:
    """Return native generated-solver records with executed trials."""
    columns = ("model", "dim", "noise_std", "problem_id", "mode", "strategy", "recorded_trials")
    rows = []
    for record in IOHTraceReader(trace_root).load_provenance_records():
        if (
            not record.get("model")
            or "baseline" in record
            or record.get("evaluation_kind", "native") != "native"
            or record["n_runs"] <= 0
        ):
            continue
        strategy = record.get("strategy", "baseline")
        mode = record.get("mode")
        if mode not in {"explicit", "implicit"}:
            folder = record["solver_folder"]
            if folder.endswith("_implicit"):
                mode = "implicit"
            elif folder.endswith("_noisy") or (
                record.get("noise_std") == 0 and folder.endswith(f"_{strategy}")
            ):
                mode = "explicit"
            else:
                mode = "unknown"
        rows.append(
            (
                record["model"],
                record.get("dim"),
                record.get("noise_std"),
                record.get("problem_id"),
                mode,
                strategy,
                record["n_runs"],
            )
        )
    return pd.DataFrame(rows, columns=columns).dropna(subset=["dim", "noise_std", "problem_id"])
