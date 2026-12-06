"""Validate saved benchmark traces and export publication figures."""

import csv
import json
import re
import struct
import warnings
import zlib
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import plotly.io as pio
from notebooks.analysis.publication.data import PublicationData
from notebooks.analysis.publication.plan import FigureSpec, SeriesSpec, figure_groups
from notebooks.analysis.publication.render import (
    CONVERGENCE_RULE,
    TARGET_RULE,
    PublicationPanel,
    build_aggregate_ecdf,
    build_profiles,
)

BUDGET = 100_000


def _prepare(data: PublicationData, spec: FigureSpec) -> tuple[list[PublicationPanel], list[dict]]:
    panels = []
    evidence = []
    for problem in spec.problem_ids:
        settings = defaultdict(dict)
        trial_sources = defaultdict(dict)
        for item in spec.series:
            result = data.load(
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
                    **result.metadata,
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
            name = ""
            if len(settings) > 1:
                name = f"{dimension}D · σ={noise:g}"
            panels.append(
                PublicationPanel(
                    problem,
                    name,
                    curves,
                    noise_std=noise,
                    trial_sources=trial_sources[dimension, noise],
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
                raise ValueError("Selected traces have conflicting recorded execution constraints.")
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


def _mode_filename_token(series: tuple[SeriesSpec, ...]) -> str | None:
    modes = {item.mode for item in series if item.mode is not None}
    if not modes:
        return None
    return "explicit_vs_implicit" if len(modes) > 1 else next(iter(modes))


def _png_destination(
    folder: Path,
    slug: str,
    kind: str,
    reserved: set[Path],
    *,
    mode: str | None = None,
) -> Path:
    """Reserve each output path before rendering so a collision cannot overwrite a figure."""
    stem = re.sub(r"(?<=\d)\.(?=\d)", "d", slug)
    if mode and not all(token in stem.split("_") for token in mode.split("_")):
        stem = f"{stem}_{mode}"
    path = folder / f"{stem}_{kind}.png"
    if path in reserved:
        raise ValueError(f"Duplicate figure output path: {path}")
    reserved.add(path)
    return path


def _write_png(figure, path: Path) -> Path:
    """Render a high-resolution PNG with 300 DPI metadata."""
    raster = figure.to_image(format="png", scale=4)
    pixels_per_metre = round(300 / 0.0254)
    chunk_data = b"pHYs" + struct.pack(">IIB", pixels_per_metre, pixels_per_metre, 1)
    density = struct.pack(">I", 9) + chunk_data + struct.pack(">I", zlib.crc32(chunk_data))
    # Kaleido emits an IHDR first. Replace any existing density chunk.
    if not raster.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Kaleido did not return a PNG.")
    chunks = [raster[:8]]
    offset = 8
    while offset < len(raster):
        length = struct.unpack_from(">I", raster, offset)[0]
        end = offset + length + 12
        kind = raster[offset + 4 : offset + 8]
        if kind != b"pHYs":
            chunks.append(raster[offset:end])
        if kind == b"IHDR":
            chunks.append(density)
        offset = end

    path.write_bytes(b"".join(chunks))
    return path


def _validate_successful_paths(root: Path, output: Path, rows: list[dict]) -> None:
    successful = [row for row in rows if row["status"] == "exported"]
    paths = [(root / row["path"]).resolve() for row in successful]
    if len(paths) != len(set(paths)):
        raise ValueError("Successful manifest entries do not have unique PNG paths.")
    for row, path in zip(successful, paths, strict=True):
        if (
            not path.is_relative_to(output)
            or path.suffix.lower() != ".png"
            or not path.name.endswith(f"_{row['kind']}.png")
            or not path.is_file()
        ):
            raise ValueError(
                f"A successful {row['kind']} manifest entry does not map to an existing PNG: "
                f"{row['path']}"
            )


def _export_compact_figures(
    data, discovery, output: Path, reserved: set[Path], *, pdf: bool
) -> list[dict]:
    from notebooks.analysis.publication.compact_plan import compact_plan
    from notebooks.analysis.publication.render import build_compact_ecdf

    rows = []
    for spec in compact_plan(discovery):
        folder = output / spec.folder
        folder.mkdir(parents=True, exist_ok=True)
        base = {
            "group": spec.folder,
            "figure": spec.slug,
            "kind": "aggregate_ecdf",
            "purpose": spec.purpose,
            "limitation": spec.limitation,
            "functions": ";".join(
                map(
                    str,
                    sorted(
                        {problem for panel in spec.panels for problem in panel.spec.problem_ids}
                    ),
                )
            ),
            "budget": BUDGET,
            "trial_schedule": "Instances 2–21 paired with seeds 44–63",
            "comparison_policy": (
                "descriptive" if spec.descriptive else "matched generated execution constraints"
            ),
            "plan_version": "v3",
            "target_rule": TARGET_RULE + " Aggregate ECDFs weight functions equally.",
        }
        panel_metadata = {}
        panel_inputs = {}
        mode_by_panel = {}
        sources = []
        try:
            for panel in spec.panels:
                if panel.title in panel_inputs:
                    raise ValueError(f"Duplicate display panel title: {panel.title}")
                inputs, evidence = _prepare(data, panel.spec)
                panel_inputs[panel.title] = inputs
                mode_by_panel[panel.title] = _mode_filename_token(panel.spec.series)
                panel_metadata[panel.title] = {
                    "functions": panel.spec.problem_ids,
                    "purpose": panel.spec.purpose,
                    "limitation": panel.spec.limitation,
                    "strict_timeout": panel.spec.strict_timeout,
                }
                sources.extend({**source, "panel": panel.title} for source in evidence)
            figure, targets = build_compact_ecdf(panel_inputs, budget=BUDGET)
        except ValueError as error:
            rows.append(base | {"status": "skipped", "reason": str(error), "path": ""})
            continue
        base.update(
            compact_panels=json.dumps(panel_metadata),
            targets=json.dumps(targets),
            sources=json.dumps(sources, default=str, sort_keys=True),
        )
        all_modes = tuple(item for panel in spec.panels for item in panel.spec.series)
        destination = _png_destination(
            folder,
            spec.slug,
            "aggregate_ecdf",
            reserved,
            mode=_mode_filename_token(all_modes),
        )
        try:
            path = _write_png(figure, destination)
        except (OSError, ValueError, RuntimeError) as error:
            rows.append(base | {"status": "export failed", "reason": str(error), "path": ""})
            continue
        rows.append(
            base | {"status": "exported", "reason": "", "path": str(path.relative_to(data.root))}
        )
        if spec.function_profiles:
            profile_dir = output / "02_function_profiles"
            profile_dir.mkdir(exist_ok=True)
            for index, (title, inputs) in enumerate(panel_inputs.items(), start=1):
                slug = f"{spec.slug}_{index:02d}"
                convergence, ecdf, arrays = build_profiles(inputs, budget=BUDGET, targets=targets)
                profile_sources = [source for source in sources if source["panel"] == title]
                panel = panel_metadata[title]
                profile = base | {
                    "group": profile_dir.name,
                    "figure": slug,
                    "functions": ";".join(map(str, panel["functions"])),
                    "purpose": f"{spec.purpose} {title}",
                    "comparison_policy": "matched generated execution constraints"
                    if panel["strict_timeout"]
                    else "descriptive",
                    "compact_panels": "",
                    "targets": json.dumps(arrays),
                    "sources": json.dumps(profile_sources, default=str, sort_keys=True),
                }
                for kind, profile_figure in (("convergence", convergence), ("ecdf", ecdf)):
                    destination = _png_destination(
                        profile_dir, slug, kind, reserved, mode=mode_by_panel[title]
                    )
                    try:
                        image = _write_png(profile_figure, destination)
                        rows.append(
                            profile
                            | {
                                "kind": kind,
                                "status": "exported",
                                "reason": "",
                                "path": str(image.relative_to(data.root)),
                            }
                        )
                    except (OSError, ValueError, RuntimeError) as error:
                        rows.append(
                            profile
                            | {
                                "kind": kind,
                                "status": "export failed",
                                "reason": str(error),
                                "path": "",
                            }
                        )
                        continue
                    if pdf:
                        profile_figure.write_image(destination.with_suffix(".pdf"))
        if pdf:
            pdf_path = path.with_suffix(".pdf")
            try:
                figure.write_image(pdf_path)
            except (OSError, ValueError, RuntimeError) as error:
                warnings.warn(f"Could not export {pdf_path}: {error}", stacklevel=2)
    return rows


def export_publication_figures(
    root: Path, *, pdf: bool = False, revised: bool = False, compact: bool = False
) -> Path:
    pio.defaults.mathjax = None
    root = root.resolve()
    data = PublicationData(root)
    output = root / "results" / "thesis_figures"
    output.mkdir(parents=True, exist_ok=True)
    revised = revised or compact
    if revised:
        from notebooks.analysis.publication.data import discover_conditions
        from notebooks.analysis.publication.evidence import export_figure_inventory
        from notebooks.analysis.publication.plan import (
            PLAN_VERSION,
            comparison_plan,
            family_panels,
        )

        discovery = discover_conditions(data)
        plan_version = "v3" if compact else PLAN_VERSION
        catalog = {
            "plan_version": plan_version,
            "eligible": [
                {
                    **condition.metadata,
                    "model": condition.model,
                    "problem_id": condition.problem_id,
                    "dimension": condition.dimension,
                    "noise_std": condition.noise_std,
                    "mode": condition.mode,
                    "strategy": condition.strategy,
                    "classical": condition.is_reference,
                }
                for condition in discovery.eligible
            ],
            "excluded": discovery.excluded,
        }
        (output / "figure_catalog.json").write_text(
            json.dumps(catalog, default=str, indent=2), encoding="utf-8"
        )
        export_figure_inventory(data, discovery, output)
        specs = comparison_plan(discovery) if compact else comparison_plan()
    else:
        specs = figure_groups()
    reserved: set[Path] = set()
    rows = _export_compact_figures(data, discovery, output, reserved, pdf=pdf) if compact else []
    for spec in specs:
        families = family_panels(spec) if revised else None
        group = spec.folder
        if compact and spec.kinds != ("aggregate_ecdf",):
            group = f"supplement/{group}"
        folder = output / group
        folder.mkdir(parents=True, exist_ok=True)
        base = {
            "group": group,
            "figure": spec.slug,
            "purpose": spec.purpose,
            "limitation": spec.limitation,
            "functions": ";".join(map(str, spec.problem_ids)),
            "budget": BUDGET,
            "trial_schedule": "Instances 2–21 paired with seeds 44–63",
            "comparison_policy": "matched generated execution constraints"
            if spec.strict_timeout
            else "descriptive",
            "sources": "",
            "targets": "",
            "target_rule": "",
        }
        if revised:
            base.update(plan_version=plan_version, aggregate_groups=json.dumps(families))
        try:
            panels, evidence = _prepare(data, spec)
            base["sources"] = json.dumps(evidence, default=str, sort_keys=True)
            if spec.kinds == ("aggregate_ecdf",):
                aggregate, targets = build_aggregate_ecdf(panels, budget=BUDGET, families=families)
                figures = {"aggregate_ecdf": aggregate}
            else:
                convergence, ecdf, targets = build_profiles(panels, budget=BUDGET)
                figures = {"convergence": convergence, "ecdf": ecdf}
        except ValueError as error:
            for kind in spec.kinds:
                rows.append(
                    base | {"kind": kind, "status": "skipped", "reason": str(error), "path": ""}
                )
            continue
        for kind in spec.kinds:
            details = base | {
                "kind": kind,
                "targets": json.dumps(targets) if revised or kind != "convergence" else "",
                "target_rule": (
                    TARGET_RULE + " Aggregate ECDFs weight functions equally."
                    if revised or kind != "convergence"
                    else ""
                ),
            }
            destination = _png_destination(
                folder,
                spec.slug,
                kind,
                reserved,
                mode=_mode_filename_token(spec.series),
            )
            try:
                path = _write_png(figures[kind], destination)
            except (OSError, ValueError, RuntimeError) as error:
                rows.append(details | {"status": "export failed", "reason": str(error), "path": ""})
                continue
            rows.append(
                details | {"status": "exported", "reason": "", "path": str(path.relative_to(root))}
            )
            if pdf:
                pdf_path = path.with_suffix(".pdf")
                try:
                    figures[kind].write_image(pdf_path)
                except (OSError, ValueError, RuntimeError) as error:
                    warnings.warn(f"Could not export {pdf_path}: {error}", stacklevel=2)

    _validate_successful_paths(root, output, rows)
    fields = list(dict.fromkeys(field for row in rows for field in row))
    with (output / "figure_manifest.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    report = [
        "# Publication figure report",
        "",
        f"Exported at {datetime.now(UTC).isoformat()}",
        "",
        f"Files exported: {sum(row['status'] == 'exported' for row in rows)}",
        "",
        "Generated optimizer comparisons require matching recorded execution constraints unless marked "
        "descriptive. Classical timeout or execution metadata may be unavailable and is identified "
        "in the manifest. Each optimizer uses the recorded instance and seed pairs.",
        "",
        CONVERGENCE_RULE,
        "",
        *(
            [
                f"Validated conditions: {len(discovery.eligible)}.",
                f"Excluded provenance artifacts: {len(discovery.excluded)}. "
                "The figure catalog lists each exclusion and its validation evidence.",
                "Inventory trial and failure totals use eligible native champion conditions. "
                "The inventory separately counts failures from excluded conditions. "
                "The failure export identifies whether its source condition was eligible.",
                "",
                "## Trial trace alignment findings",
                "",
                *(
                    f"- {item.metadata['provenance_path']}: recovered the scheduled trial traces "
                    f"from {item.metadata['trace_recovery']['ioh_trace_count']} logged runs "
                    "using validated provenance indices. See the catalog for selected indices."
                    for item in discovery.eligible
                    if "trace_recovery" in item.metadata
                ),
                *(
                    f"- {item['provenance_path']}: {item['reason']}"
                    for item in discovery.excluded
                    if item.get("validation_details")
                    or "misaligned" in str(item["reason"]).lower()
                    or "missing trace" in str(item["reason"]).lower()
                ),
                "",
            ]
            if revised
            else []
        ),
        "## Skipped or failed exports",
        "",
        *(
            f"- {row['group']}/{row['figure']} ({row['kind']}): {row['reason']}"
            for row in rows
            if row["status"] != "exported"
        ),
    ]
    (output / "figure_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    (output / "README.md").write_text(
        "# Publication figures\n\n"
        "The numbered directories contain the main figures, as 300 DPI PNGs. "
        "The appendix contains per-function profiles. Use figure_manifest.csv for the source evidence "
        "and target arrays, and figure_report.md for omitted figures.\n",
        encoding="utf-8",
    )
    if revised and any(row["status"] == "exported" for row in rows):
        from notebooks.analysis.publication.curve_export import export_publication_curves

        export_publication_curves(root, manifest=output / "figure_manifest.csv")
    return output
