"""Coordinate publication analysis and write figure, evidence, and curve artifacts."""

import csv
import gzip
import json
import re
import struct
import warnings
import zlib
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import plotly.io as pio
from notebooks.analysis.publication.analysis import (
    CONVERGENCE_RULE,
    DEFAULT_BUDGET,
    OBSERVATION_RULE,
    TARGET_RULE,
    PublicationAnalysis,
)
from notebooks.analysis.publication.data import Discovery, PublicationData
from notebooks.analysis.publication.plan import (
    CompactFigure,
    PublicationPlanner,
    SeriesSpec,
    family_panels,
)
from notebooks.analysis.publication.render import FigureRenderer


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


# Evidence artifact schemas.
_CONDITION = ("model", "problem_id", "dimension", "noise_std", "mode", "strategy")
_FAILURE = (
    "champion_experiment_id",
    "champion_iteration_id",
    "algorithm_name",
    "instance_id",
    "seed",
    "runtime_seconds",
    "timeout_seconds",
    "evaluations_used",
    "error_type",
    "error_message",
    "trace_availability",
    "eligible_condition",
    "provenance_path",
)


class PublicationExporter:
    """Export publication figures and their evidence from saved benchmark data."""

    def __init__(self, root: Path, *, output: Path | None = None, pdf: bool = False) -> None:
        self.root = root.resolve()
        self.output = (output or self.root / "results" / "thesis_figures").resolve()
        self.pdf = pdf

    @staticmethod
    def _mode_filename_token(series: tuple[SeriesSpec, ...]) -> str | None:
        modes = {item.mode for item in series if item.mode is not None}
        if not modes:
            return None
        return "explicit_vs_implicit" if len(modes) > 1 else next(iter(modes))

    @staticmethod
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

    @staticmethod
    def _write_png(figure, path: Path) -> Path:
        """Render a high-resolution PNG with 300 DPI metadata."""
        raster = figure.to_image(format="png", scale=4)
        pixels_per_metre = round(300 / 0.0254)
        chunk_data = b"pHYs" + struct.pack(">IIB", pixels_per_metre, pixels_per_metre, 1)
        density = struct.pack(">I", 9) + chunk_data + struct.pack(">I", zlib.crc32(chunk_data))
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

    @staticmethod
    def _write_pdf(figure, path: Path) -> None:
        """Write a vector copy without invalidating a successful PNG."""
        try:
            figure.write_image(path)
        except (OSError, ValueError, RuntimeError) as error:
            warnings.warn(f"Could not export {path}: {error}", stacklevel=2)

    def _validate_successful_paths(self, rows: list[dict]) -> None:
        successful = [row for row in rows if row["status"] == "exported"]
        paths = [(self.root / row["path"]).resolve() for row in successful]
        if len(paths) != len(set(paths)):
            raise ValueError("Successful manifest entries do not have unique PNG paths.")
        for row, path in zip(successful, paths, strict=True):
            if (
                not path.is_relative_to(self.output)
                or path.suffix.lower() != ".png"
                or not path.name.endswith(f"_{row['kind']}.png")
                or not path.is_file()
            ):
                raise ValueError(
                    f"A successful {row['kind']} manifest entry does not map to an existing PNG: "
                    f"{row['path']}"
                )

    @staticmethod
    def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict]) -> None:
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    def _write_inventory(self, data: PublicationData, discovery: Discovery) -> None:
        coverage, inventory, failures = data.inventory_records(discovery)
        metrics = (
            "synthesis_runs",
            "recorded_candidates",
            "selected_champions",
            "eligible_champions",
            "benchmark_trials",
            "failed_trials",
        )
        self._write_csv(self.output / "experimental_coverage.csv", _CONDITION + metrics, coverage)
        self._write_csv(
            self.output / "experimental_inventory.csv",
            ("model", *metrics, "failed_trials_excluded"),
            inventory,
        )
        self._write_csv(self.output / "benchmark_failures.csv", _CONDITION + _FAILURE, failures)

    def _export_compact_figures(
        self,
        data: PublicationData,
        figures: tuple[CompactFigure, ...],
        analysis: PublicationAnalysis,
        renderer: FigureRenderer,
        reserved: set[Path],
    ) -> list[dict]:
        rows = []
        for spec in figures:
            folder = self.output / spec.folder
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
                "budget": DEFAULT_BUDGET,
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
                    inputs, evidence = data.prepare_figure(panel.spec)
                    panel_inputs[panel.title] = inputs
                    mode_by_panel[panel.title] = self._mode_filename_token(panel.spec.series)
                    panel_metadata[panel.title] = {
                        "functions": panel.spec.problem_ids,
                        "purpose": panel.spec.purpose,
                        "limitation": panel.spec.limitation,
                        "strict_timeout": panel.spec.strict_timeout,
                    }
                    sources.extend({**source, "panel": panel.title} for source in evidence)
                prepared = analysis.prepare(
                    [panel for group in panel_inputs.values() for panel in group],
                    distinct_series=True,
                )
                aggregates = analysis.aggregate_panels(panel_inputs, prepared)
                figure, targets = renderer.build_compact_ecdf(
                    panel_inputs, prepared, aggregates, budget=DEFAULT_BUDGET
                )
            except ValueError as error:
                rows.append(base | {"status": "skipped", "reason": str(error), "path": ""})
                continue
            base.update(
                compact_panels=json.dumps(panel_metadata),
                targets=json.dumps(targets),
                sources=json.dumps(sources, default=str, sort_keys=True),
            )
            all_modes = tuple(item for panel in spec.panels for item in panel.spec.series)
            destination = self._png_destination(
                folder,
                spec.slug,
                "aggregate_ecdf",
                reserved,
                mode=self._mode_filename_token(all_modes),
            )
            written = self._write_figure(figure, destination, base)
            rows.append(written)
            if written["status"] != "exported":
                continue
            if spec.function_profiles:
                profile_dir = self.output / "02_function_profiles"
                profile_dir.mkdir(exist_ok=True)
                for index, (title, inputs) in enumerate(panel_inputs.items(), start=1):
                    slug = f"{spec.slug}_{index:02d}"
                    profile_prepared = analysis.prepare(inputs, targets)
                    convergence, ecdf, arrays = renderer.build_profiles(
                        inputs, profile_prepared, budget=DEFAULT_BUDGET
                    )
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
                        destination = self._png_destination(
                            profile_dir, slug, kind, reserved, mode=mode_by_panel[title]
                        )
                        rows.append(
                            self._write_figure(
                                profile_figure,
                                destination,
                                profile | {"kind": kind},
                            )
                        )
        return rows

    def _write_figure(self, figure, destination: Path, metadata: dict) -> dict:
        """Write one PNG and optional PDF, recording PNG success as the artifact status."""
        try:
            path = self._write_png(figure, destination)
        except (OSError, ValueError, RuntimeError) as error:
            return metadata | {"status": "export failed", "reason": str(error), "path": ""}
        if self.pdf:
            self._write_pdf(figure, path.with_suffix(".pdf"))
        return metadata | {
            "status": "exported",
            "reason": "",
            "path": str(path.relative_to(self.root)),
        }

    def export_all(self) -> Path:
        """Export the authoritative compact figure plan and all associated artifacts."""
        destination = self.export_figures()
        manifest = destination / "figure_manifest.csv"
        try:
            self.export_curves(manifest)
        except ValueError as error:
            if not str(error).startswith("No exported figures found in "):
                raise
        return destination

    def export_figures(self) -> Path:
        """Export figures, catalog, evidence, and reports without numerical JSON reconstruction."""
        root = self.root
        output = self.output
        pio.defaults.mathjax = None
        data = PublicationData(root)
        output.mkdir(parents=True, exist_ok=True)
        discovery = data.discover()
        analysis = PublicationAnalysis(DEFAULT_BUDGET)
        renderer = FigureRenderer()
        plan_version = "v3"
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
        self._write_inventory(data, discovery)
        specs, compact_figures = PublicationPlanner(discovery).build()
        reserved: set[Path] = set()
        rows = self._export_compact_figures(data, compact_figures, analysis, renderer, reserved)
        for spec in specs:
            families = family_panels(spec)
            group = spec.folder
            if spec.kinds != ("aggregate_ecdf",):
                group = f"supplement/{group}"
            folder = output / group
            folder.mkdir(parents=True, exist_ok=True)
            base = {
                "group": group,
                "figure": spec.slug,
                "purpose": spec.purpose,
                "limitation": spec.limitation,
                "functions": ";".join(map(str, spec.problem_ids)),
                "budget": DEFAULT_BUDGET,
                "trial_schedule": "Instances 2–21 paired with seeds 44–63",
                "comparison_policy": "matched generated execution constraints"
                if spec.strict_timeout
                else "descriptive",
                "sources": "",
                "targets": "",
                "target_rule": "",
            }
            base.update(plan_version=plan_version, aggregate_groups=json.dumps(families))
            try:
                panels, evidence = data.prepare_figure(spec)
                base["sources"] = json.dumps(evidence, default=str, sort_keys=True)
                prepared = analysis.prepare(panels)
                if spec.kinds == ("aggregate_ecdf",):
                    aggregate_groups = families or {
                        "All selected functions": tuple(panel.problem_id for panel in panels)
                    }
                    by_group = {
                        name: tuple(panel for panel in panels if panel.problem_id in functions)
                        for name, functions in aggregate_groups.items()
                    }
                    aggregates = analysis.aggregate_panels(by_group, prepared)
                    aggregate, targets = renderer.build_aggregate_ecdf(
                        panels,
                        prepared,
                        aggregates,
                        budget=DEFAULT_BUDGET,
                        families=families,
                    )
                    figures = {"aggregate_ecdf": aggregate}
                else:
                    convergence, ecdf, targets = renderer.build_profiles(
                        panels, prepared, budget=DEFAULT_BUDGET
                    )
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
                    "targets": json.dumps(targets),
                    "target_rule": TARGET_RULE + " Aggregate ECDFs weight functions equally.",
                }
                destination = self._png_destination(
                    folder,
                    spec.slug,
                    kind,
                    reserved,
                    mode=self._mode_filename_token(spec.series),
                )
                rows.append(self._write_figure(figures[kind], destination, details))

        self._validate_successful_paths(rows)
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
        return output

    def export_curves(self, manifest: Path | None = None, destination: Path | None = None) -> Path:
        """Reconstruct numerical curves from an existing publication manifest."""
        root = self.root
        data = PublicationData(root)
        manifest = (
            manifest or root / "results" / "thesis_figures" / "figure_manifest.csv"
        ).resolve()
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
            active_analysis = PublicationAnalysis(budget)
            grid = active_analysis.grid
            curves = []
            by_panel_and_solver: dict[tuple[str | None, str], list[tuple[dict, np.ndarray]]] = (
                defaultdict(list)
            )
            compact_panels = json.loads(reference.get("compact_panels") or "null")
            for source in json.loads(source_json):
                problem = source["problem_id"]
                key = json.dumps(source, sort_keys=True)
                if key not in loaded:
                    historical = data.load_from_manifest(source)
                    loaded[key] = (historical.runs, historical.metadata["failures"])
                runs, failures = loaded[key]
                array = active_analysis.validate_targets(
                    targets[str(problem)], f"Saved targets for {group}/{slug}/f{problem}"
                )
                stats = active_analysis.compute_statistics(runs, array)
                curves.append(
                    {
                        **source,
                        "terminal_failures": failures,
                        "median_clean_best_so_far_gap": _numbers(stats.median),
                        "q25_clean_best_so_far_gap": _numbers(stats.lower),
                        "q75_clean_best_so_far_gap": _numbers(stats.upper),
                        "ecdf": _numbers(stats.ecdf),
                    }
                )
                by_panel_and_solver[source.get("panel"), source["label"]].append(
                    (source, stats.ecdf)
                )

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
                        aggregate = active_analysis.aggregate_ecdf(
                            {problem: {solver: by_function[problem][1]} for problem in subset},
                            subset,
                        )[solver]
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
                json.dump(
                    payload, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                )
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    def export_evidence(self) -> None:
        """Write coverage, inventory, and eligible/excluded failure evidence."""
        data = PublicationData(self.root)
        discovery = data.discover()
        self.output.mkdir(parents=True, exist_ok=True)
        self._write_inventory(data, discovery)
