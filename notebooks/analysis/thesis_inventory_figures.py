"""Inventory existing profile PNGs and possible numerical source snapshots."""

import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zipfile import BadZipFile

import numpy as np

_MODES = {
    "02_explicit": "explicit",
    "03_implicit": "implicit",
    "04_implicit_vs_explicit": "comparison",
}
_KINDS = {
    "target_precision_ecdf.png": "ecdf",
    "convergence_trajectories.png": "convergence",
    "implicit_vs_noisy_convergence.png": "convergence",
}

ProfileKey = tuple[str, str, int, float]


def _snapshots(root: Path) -> tuple[dict[ProfileKey, list[dict]], list[str]]:
    candidates: dict[ProfileKey, list[dict]] = defaultdict(list)
    unreadable: list[str] = []
    for manifest in sorted((root / "results/analysis/profiles").glob("*/*/manifest.json")):
        relative = manifest.relative_to(root).as_posix()
        try:
            metadata = json.loads(manifest.read_text(encoding="utf-8"))
            if metadata["kind"] != "profiles":
                continue
            array_path = manifest.with_name("arrays.npz")
            expected_hash = metadata.get("files", {}).get("arrays.npz")
            if (
                expected_hash
                and hashlib.sha256(array_path.read_bytes()).hexdigest() != expected_hash
            ):
                raise ValueError("Snapshot arrays fail the recorded checksum")
            snapshot_rows = []
            with np.load(array_path, allow_pickle=False) as arrays:
                for condition in metadata["conditions"]:
                    targets = np.asarray(arrays[f"{condition['key']}_targets"], dtype="<f8")
                    if targets.ndim != 1 or not targets.size or not np.isfinite(targets).all():
                        raise ValueError("Invalid target array")
                    key = (
                        metadata["mode"],
                        condition["model"],
                        int(condition["dim"]),
                        float(condition["noise_std"]),
                    )
                    snapshot_rows.append(
                        (
                            key,
                            {
                                "manifest": relative,
                                "target_sha256": hashlib.sha256(targets.tobytes()).hexdigest(),
                                "target_count": int(targets.size),
                                "problem_ids": condition["problems"],
                                "solver_labels": condition["solvers"],
                            },
                        )
                    )
            for key, row in snapshot_rows:
                candidates[key].append(row)
        except (
            AttributeError,
            BadZipFile,
            EOFError,
            IndexError,
            KeyError,
            OSError,
            TypeError,
            ValueError,
        ):
            unreadable.append(relative)
    return candidates, unreadable


def collect_visualizations(root: Path) -> list[dict]:
    """List the retained figures and distinguish path metadata from snapshot evidence."""
    candidates, unreadable = _snapshots(root)
    figure_root = root / "results/figures"
    rows = []
    for png in sorted(figure_root.glob("*/*/*/*/*.png")):
        folder, model, dimension, noise, filename = png.relative_to(figure_root).parts
        if folder not in _MODES or filename not in _KINDS:
            continue
        if (
            not (
                "qwen" in model.lower() or "claude" in model.lower() or model == "openai.gpt-6-luna"
            )
            or "deepseek" in model.lower()
        ):
            continue
        if not dimension.endswith("D") or not noise.startswith("std_"):
            continue
        try:
            dim, std = int(dimension[:-1]), float(noise.removeprefix("std_"))
        except ValueError:
            continue
        mode = _MODES[folder]
        matches = candidates.get((mode, model, dim, std), [])
        fingerprints = sorted({match["target_sha256"] for match in matches})
        status = "No matching readable snapshot"
        if matches:
            status = "Matching snapshots found; PNG source unverified"
            if len(fingerprints) > 1:
                status += "; candidate target arrays differ"
        rows.append(
            {
                "path": png.relative_to(root).as_posix(),
                "figure_kind": _KINDS[filename],
                "profile_mode": mode,
                "model_id": model,
                "dimension": dim,
                "noise_std": std,
                "png_modified_utc": datetime.fromtimestamp(
                    png.stat().st_mtime, tz=timezone.utc
                ).isoformat(),
                "snapshot_status": status,
                "candidate_snapshots": json.dumps(matches, sort_keys=True),
                "target_fingerprints": json.dumps(fingerprints),
                "target_count": json.dumps(sorted({match["target_count"] for match in matches})),
                "snapshot_problem_ids": json.dumps([match["problem_ids"] for match in matches]),
                "snapshot_solver_labels": json.dumps([match["solver_labels"] for match in matches]),
                "unreadable_profile_snapshots": json.dumps(unreadable),
            }
        )
    return rows
