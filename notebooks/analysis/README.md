# Analysis workflows

[Documentation map](../../docs/README.md) · [Benchmark protocol](../../docs/benchmark_protocol.md)

Analysis entry points read saved benchmark or synthesis data. They do not launch
experiments.

## Structure

```text
analysis/
├── benchmark/
│   ├── 06_convergence_ecdf_and_ablations.ipynb
│   ├── audit_observed.py
│   └── plotting/                 # Benchmark comparison plots and exports
├── inventory/
│   ├── inventory.ipynb
│   ├── workflow.py               # Study and experiment inventory
│   └── visualizations.py          # Existing figure and snapshot inventory
├── publication/
│   ├── figures.ipynb
│   ├── data.py                    # Champion, provenance and trace validation
│   ├── plan.py                    # Authoritative publication comparisons
│   ├── analysis.py                # Shared numerical curve preparation
│   ├── render.py                  # Plotly presentation
│   └── exporter.py                # Workflow and artifact export
└── synthesis/
    └── synthesis_generations.ipynb
```

## Workflows

- `benchmark/06_convergence_ecdf_and_ablations.ipynb` uses the neighboring
  `benchmark/plotting/` package for benchmark figures and exports.
- `publication/figures.ipynb` uses `PublicationExporter.export_all()` for the
  complete compact publication workflow, or `export_curves()` to reconstruct
  numerical data from an existing manifest.
- `inventory/inventory.ipynb` calls `inventory.workflow.export_inventory`.
- `synthesis/synthesis_generations.ipynb` summarizes recorded synthesis
  generations.
- `benchmark/audit_observed.py` supports the repository-level audit notebook.

Publication data validation, planning, calculation, rendering, and artifact export
live in `publication/`. `PublicationExporter` coordinates these components. The
general study inventory lives separately in `inventory/`. Saved result directories
and notebook outputs are retained; changing analysis code does not regenerate them
automatically.

The publication flow is `PublicationData` → `PublicationPlanner` →
`PublicationAnalysis` → `FigureRenderer` → `PublicationExporter` artifact writes.
`export_all()` builds the current compact plan, its supplementary figures, the
inventory and provenance outputs, and the numerical curve archive. `export_figures()`
omits only the numerical archive; `export_curves()` can rebuild that archive from an
existing manifest without loading current champions.
