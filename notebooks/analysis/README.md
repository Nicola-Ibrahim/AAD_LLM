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
│   ├── figures.py                 # Validated figure export orchestration
│   ├── plan.py                    # Frozen comparison selections and policies
│   ├── compact_plan.py           # Discovery-driven compact selections
│   ├── data.py                    # Champion, provenance and trace validation
│   ├── render.py                  # Plotly presentation
│   ├── curves.py                  # Shared numerical curve preparation
│   ├── curve_export.py            # Numerical curve artifact export
│   ├── evidence.py               # Publication provenance and failure evidence
│   └── labels.py                 # Canonical display labels
└── synthesis/
    └── synthesis_generations.ipynb
```

## Workflows

- `benchmark/06_convergence_ecdf_and_ablations.ipynb` uses the neighboring
  `benchmark/plotting/` package for benchmark figures and exports.
- `publication/figures.ipynb` calls
  `publication.figures.export_publication_figures` and
  `publication.curve_export.export_publication_curves`.
- `inventory/inventory.ipynb` calls `inventory.workflow.export_inventory`.
- `synthesis/synthesis_generations.ipynb` summarizes recorded synthesis
  generations.
- `benchmark/audit_observed.py` supports the repository-level audit notebook.

Publication figure selection, validation, curve preparation, rendering, numerical
export, and publication evidence live in `publication/`. The general study
inventory lives separately in `inventory/`. Saved result directories and notebook
outputs are retained; changing analysis code does not regenerate them automatically.
