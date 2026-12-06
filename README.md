# LLaMEA Noisy BBOB Optimization Algorithm Evolution

`aad-llm` is a research framework for automated algorithm discovery. It uses
[LLaMEA](https://github.com/XuYuey/LLM-Evolutionary-Algorithm) to evolve Python
implementations of continuous black-box optimizers, evaluates them on BBOB
(Black-Box Optimization Benchmarking) functions with configurable noise, and
then independently compares discovered champions with classical optimizers.

The project is notebook-first: configure an experimental matrix, synthesize
candidate algorithms with an LLM, benchmark saved champions, and analyse the
resulting traces statistically.

## Architecture diagrams

Two complementary, C4-inspired views show the same system at different depths.
“Level 0” and “Level 1” below are project-specific overview/detail labels, not
the standard C4 system-context/container levels.

### Level 0 — Workflow overview

The compact view introduces the main workflows and supporting capabilities.

```mermaid
%%{init: {"theme":"base","themeVariables":{"background":"#f2e6ff","clusterBkg":"#faf9fc","clusterBorder":"#d8d2e3","lineColor":"#64748b","edgeLabelBackground":"#f2e6ff","fontFamily":"Arial, Helvetica, sans-serif","fontSize":"15px"},"flowchart":{"curve":"basis","htmlLabels":true,"nodeSpacing":40,"rankSpacing":32,"padding":20,"wrappingWidth":1000},"markdownAutoWrap":false,"themeCSS":".label, .nodeLabel, .edgeLabel, .cluster-label { font-family: Arial, Helvetica, sans-serif !important; } .cluster rect { filter: none !important; }"}}%%
flowchart TD
    accTitle: From generated algorithms to measured performance
    accDescr: Two workflow contexts, evolution and benchmark, share execution and persistence capabilities; notebook researchers orchestrate workflows and own figure presentation.
    Researcher("<b>Notebook researcher</b><br/>Configuration · orchestration · figures · exports")

    subgraph Evolution["Evolution · synthesis context"]
        Synthesis("<b>Algorithm synthesis</b><br/>Campaign planning · settings · sessions<br/>Generation feedback · candidate scoring")
    end

    subgraph Benchmarking["Benchmark · trials and analysis context"]
        Benchmark("<b>Benchmark and audit</b><br/>Champion selection · classical optimizers<br/>Trial execution · coverage · run status")
        Analysis("<b>Analysis and transfer</b><br/>ECDF · reliability · statistics · robustness<br/>Isolated transfer traces · notebook figures")
    end

    subgraph Support["Supporting capabilities · not separate bounded contexts"]
        Runtime("<b>Candidate execution</b><br/>LLaMEA · prompts · provider client<br/>Evaluation · guarded execution · BBOB / noise")
        Persistence("<b>Experiment persistence</b><br/>Candidate code · synthesis records · SQLite<br/>Benchmark traces · provenance")
        Provider("<b>LLM provider</b><br/>External system")
    end

    Researcher -->|starts campaigns| Synthesis
    Researcher -->|runs trials / audits| Benchmark
    Researcher -->|analyses results| Analysis
    Synthesis -->|runs synthesis| Runtime
    Synthesis -->|saves candidates| Persistence
    Benchmark -->|writes traces| Persistence
    Benchmark -->|reads candidates| Persistence
    Analysis -->|reads / transfer| Persistence
    Runtime -->|requests generations| Provider

    click Researcher "https://github.com/nicola-ibrahim/aad_llm/tree/main/notebooks"
    click Synthesis "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/campaign/service.py"
    click Benchmark "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/application/trials/coordinator.py"
    click Analysis "https://github.com/nicola-ibrahim/aad_llm/tree/main/notebooks/analysis"
    click Runtime "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/execution/executor.py"
    click Persistence "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/database/engine.py"
    click Provider "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/llm/client.py"
    classDef blue fill:#dbeafe,stroke:#2563eb,stroke-width:1.5px,color:#172554;
    classDef mint fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d;
    classDef rose fill:#ffe4e6,stroke:#e11d48,stroke-width:1.5px,color:#881337;
    classDef amber fill:#fef3c7,stroke:#d97706,stroke-width:1.5px,color:#78350f;
    classDef indigo fill:#e0e7ff,stroke:#4f46e5,stroke-width:1.5px,color:#312e81;
    class Synthesis blue;
    class Benchmark mint;
    class Analysis rose;
    class Runtime amber;
    class Researcher,Persistence,Provider indigo;
    style Provider stroke-dasharray:4 3;
    style Evolution fill:#f4f8ff,stroke:#bfdbfe,stroke-width:1px,color:#172554;
    style Benchmarking fill:#f5fbf7,stroke:#bbdfc8,stroke-width:1px,color:#14532d;
    style Support fill:#faf9fc,stroke:#d8d2e3,stroke-width:1px,color:#475569;
```

### Level 1 — Detailed system view

The detailed view expands the workflows into their components, relationships,
and code links for an in-depth understanding of the project.

```mermaid
%%{init: {"theme": "base", "themeVariables": {"background": "#f2e6ff", "clusterBkg": "#f7f7f7", "clusterBorder": "#dedede", "lineColor": "#333333", "edgeLabelBackground": "#f2e6ff", "fontFamily": "Arial, Helvetica, sans-serif", "primaryTextColor": "#111111"}, "flowchart": {"curve": "basis", "htmlLabels": true, "wrappingWidth": 1000}, "look": "classic", "fontFamily": "Arial, Helvetica, sans-serif", "markdownAutoWrap": false, "themeCSS": ".label, .nodeLabel, .edgeLabel, .cluster-label { font-family: Arial, Helvetica, sans-serif !important; }"}}%%
flowchart TD

subgraph group_synthesis["Algorithm synthesis"]
  node_campaign["Synthesis campaign<br/>[service.py]"]
  node_campaign_plan["Campaign planning<br/>[planner.py]"]
  node_synth_config["Campaign settings<br/>[settings.py]"]
  node_single_synthesis["Optimizer synthesis<br/>[service.py]"]
end

subgraph group_runtime["Candidate execution"]
  node_llamea["LLaMEA adapter<br/>[runner.py]"]
  node_prompts["Prompt construction<br/>[builder.py]"]
  node_llm_client["LLM provider client<br/>[client.py]"]
  node_candidate_evaluator["Candidate evaluator<br/>[evaluator.py]"]
  node_guarded_executor["Guarded execution<br/>[executor.py]"]
  node_problem_factory["BBOB problem factory<br/>[factory.py]"]
  node_noise_model["Noise model<br/>[noise_model.py]"]
end

subgraph group_benchmark["Benchmark and audit"]
  node_benchmark["Champion and baseline trials<br/>[coordinator.py]"]
  node_baselines["Classical optimizers<br/>[baselines.py]"]
  node_champions["Champion selection"]
  node_audit["Coverage and run audit<br/>[audit.py]"]
end

subgraph group_analysis["Analysis and transfer"]
  node_analysis["Analysis workflows<br/>[analysis/]"]
  node_analysis_services["ECDF and statistics<br/>[ecdf.py]"]
  node_transfer["Noise and transfer analysis<br/>[transfer.py]"]
  node_figures["Analysis figures<br/>[summary.py]"]
end

subgraph group_persistence["Experiment persistence"]
  node_code_store["Candidate code repository<br/>[repository.py]"]
  node_synthesis_store[("Synthesis records<br/>[repository.py]")]
  node_database[("SQLite database<br/>[engine.py]")]
  node_trace_repo["Benchmark traces"]
end

node_researcher(("Notebook researcher"))
node_llm_service{{"LLM provider"}}

node_researcher -->|"starts campaign"| node_campaign
node_researcher -->|"runs trials"| node_benchmark
node_researcher -->|"audits coverage"| node_audit
node_researcher -->|"analyses results"| node_analysis
node_campaign -->|"plans matrix"| node_campaign_plan
node_campaign -->|"loads settings"| node_synth_config
node_campaign -->|"dispatches sessions"| node_single_synthesis
node_single_synthesis -->|"runs synthesis"| node_llamea
node_llamea -->|"builds prompts"| node_prompts
node_llamea -->|"requests generations"| node_llm_client
node_llm_client -->|"calls provider"| node_llm_service
node_llamea -->|"evaluates candidates"| node_candidate_evaluator
node_candidate_evaluator -->|"executes candidate"| node_guarded_executor
node_candidate_evaluator -->|"creates objective"| node_problem_factory
node_problem_factory -->|"applies noise"| node_noise_model
node_single_synthesis -->|"persists code"| node_code_store
node_single_synthesis -->|"records iterations"| node_synthesis_store
node_benchmark -->|"runs baselines"| node_baselines
node_benchmark -->|"writes traces"| node_trace_repo
node_champions -->|"reads candidates"| node_synthesis_store
node_audit -->|"checks trace coverage"| node_trace_repo
node_analysis -->|"reads traces"| node_trace_repo
node_analysis -->|"computes metrics"| node_analysis_services
node_analysis -->|"presents results"| node_figures
node_transfer -.->|"writes isolated traces"| node_trace_repo

click node_campaign "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/campaign/service.py"
click node_campaign_plan "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/campaign/planner.py"
click node_synth_config "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/campaign/settings.py"
click node_single_synthesis "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/synthesis/service.py"
click node_llamea "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/engines/llamea/runner.py"
click node_prompts "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/engines/llamea/prompts/builder.py"
click node_llm_client "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/llm/client.py"
click node_candidate_evaluator "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/engines/llamea/evaluator.py"
click node_guarded_executor "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/execution/executor.py"
click node_problem_factory "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/problems/factory.py"
click node_noise_model "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/domain/noise_model.py"
click node_code_store "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/storage/code/repository.py"
click node_synthesis_store "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/storage/synthesis/repository.py"
click node_database "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/database/engine.py"
click node_benchmark "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/application/trials/coordinator.py"
click node_baselines "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/infra/solvers/baselines.py"
click node_champions "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/application/select_champions.py"
click node_trace_repo "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/infra/io/trace_repository.py"
click node_audit "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/application/trials/audit.py"
click node_analysis "https://github.com/nicola-ibrahim/aad_llm/tree/main/src/benchmark/application/analysis"
click node_analysis_services "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/domain/services/ecdf.py"
click node_transfer "https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/domain/services/transfer.py"
click node_figures "https://github.com/nicola-ibrahim/aad_llm/blob/main/notebooks/analysis/benchmark/plotting/summary.py"

classDef toneNeutral fill:#f8fafc,stroke:#334155,stroke-width:1.5px,color:#0f172a
classDef toneBlue fill:#dbeafe,stroke:#2563eb,stroke-width:1.5px,color:#172554
classDef toneAmber fill:#fef3c7,stroke:#d97706,stroke-width:1.5px,color:#78350f
classDef toneMint fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d
classDef toneRose fill:#ffe4e6,stroke:#e11d48,stroke-width:1.5px,color:#881337
classDef toneIndigo fill:#e0e7ff,stroke:#4f46e5,stroke-width:1.5px,color:#312e81
classDef toneTeal fill:#ccfbf1,stroke:#0f766e,stroke-width:1.5px,color:#134e4a
class node_campaign,node_campaign_plan,node_synth_config,node_single_synthesis toneBlue
class node_llamea,node_prompts,node_llm_client,node_candidate_evaluator,node_guarded_executor,node_problem_factory,node_noise_model toneAmber
class node_benchmark,node_baselines,node_champions,node_audit toneMint
class node_analysis,node_analysis_services,node_transfer,node_figures toneRose
class node_code_store,node_synthesis_store,node_database,node_trace_repo,node_researcher,node_llm_service toneIndigo
```

Both views retain the original palette and component links. GitHub controls the
rendered spacing and theme. Arrows describe workflow and data access, not Python
imports; analysis belongs to the benchmark context, not a third bounded context.

[Level 0 Mermaid source](docs/architecture/system_overview.mmd) ·
[Level 1 Mermaid source](docs/architecture/system_diagram.mmd) ·
[Context ownership and dependency rules](docs/architecture/system_architecture.md)

<details>
<summary>Component links (also available when a viewer disables diagram links)</summary>

- [campaign](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/campaign/service.py)
- [campaign plan](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/campaign/planner.py)
- [campaign settings](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/campaign/settings.py)
- [single synthesis](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/application/synthesis/service.py)
- [llamea](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/engines/llamea/runner.py)
- [prompts](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/engines/llamea/prompts/builder.py)
- [llm client](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/llm/client.py)
- [candidate evaluator](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/engines/llamea/evaluator.py)
- [guarded executor](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/execution/executor.py)
- [problem factory](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/problems/factory.py)
- [noise model](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/domain/noise_model.py)
- [code repository](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/storage/code/repository.py)
- [synthesis store](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/evolution/infra/storage/synthesis/repository.py)
- [database](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/shared/infra/database/engine.py)
- [benchmark](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/application/trials/coordinator.py)
- [baselines](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/infra/solvers/baselines.py)
- [champions](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/application/select_champions.py)
- [trace repo](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/infra/io/trace_repository.py)
- [audit](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/application/trials/audit.py)
- [analysis](https://github.com/nicola-ibrahim/aad_llm/tree/main/src/benchmark/application/analysis)
- [analysis services](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/domain/services/ecdf.py)
- [transfer](https://github.com/nicola-ibrahim/aad_llm/blob/main/src/benchmark/domain/services/transfer.py)
- [figures](https://github.com/nicola-ibrahim/aad_llm/blob/main/notebooks/analysis/benchmark/plotting/summary.py)

</details>

## What happens in an experiment

```text
Experiment configuration
  -> LLM generates or improves an optimizer implementation
  -> candidate executes in a guarded evaluation harness
  -> returned solution is validated and scored on the clean BBOB objective
  -> code and iteration telemetry are persisted
  -> best champion is independently benchmarked against CMA-ES, DE, and PSO
  -> ECDF metrics, hypothesis tests, and figures are produced
```

Generated algorithms receive only a black-box objective function, an evaluation
budget, and the problem dimension. The evaluator validates the returned point's
shape and bounds, then re-evaluates it on the un-noised objective. This makes
selection depend on the true quality of the returned solution rather than a
lucky noisy observation or a self-reported fitness value.

## Quick start

Requirements: Python 3.11–3.13 and either `uv` (recommended) or a standard
Python environment. A configured LLM provider is also required for synthesis.

### Local development with `uv`

```bash
uv sync --all-extras
uv run jupyter notebook
```

### Standard Python or remote Jupyter server

```bash
bash scripts/env.sh
jupyter notebook
```

Open the notebooks in the order below. The synthesis configuration has a large
default experiment matrix and a fixed 100,000-call candidate budget;
adjust the explicit parameters in notebook 02's setup cell before a quick experiment.

## Notebook workflow

1. [01_noise.ipynb](notebooks/01_noise.ipynb) — inspect BBOB landscapes and
   heteroscedastic noise behaviour.
2. [02_synthesis.ipynb](notebooks/02_synthesis.ipynb) — run LLaMEA synthesis
   campaigns across the configured problem matrix.
3. [03_benchmark.ipynb](notebooks/03_benchmark.ipynb) — independently run
   champions and classical baselines over repeated trials.
4. [04_audit.ipynb](notebooks/04_audit.ipynb) — audit matrix coverage, pending
   work, failures, and resumable runs.
5. [05_reliability_summary.ipynb](notebooks/analysis/05_reliability_summary.ipynb) — native reliability
   tables and the fixed-target attainment PNG.
6. [06_convergence_ecdf_and_ablations.ipynb](notebooks/analysis/benchmark/06_convergence_ecdf_and_ablations.ipynb)
   — exploratory performance, strategy ablations, and detailed convergence/ECDF sweeps.
7. [07_noise_robustness.ipynb](notebooks/analysis/07_noise_robustness.ipynb) — frozen-champion
   noise robustness only.

The three analysis notebooks run independently. Their shared Plotly builders live
in `notebooks/analysis/benchmark/plotting/`; calculations remain in the domain engines.
Calculation cells save ECDF/convergence arrays and statistical tables under
`results/analysis/`. The notebook-owned `AnalysisFigureExporter` exports PNGs
separately; saved numerical snapshots can be reloaded without recalculation.
Only intermediate numerical results are persisted for reuse—not Plotly figures
or image-export state. Each export call rebuilds and writes the requested PNGs.
Run only the sections you need and use condition filters for smaller sweeps.

Noise robustness and cross-function generalization are separate secondary
analyses, outside the native champion ranking. Cross-function evaluation is
opt-in, uses frozen clean champions, and writes isolated transfer traces.
See [the benchmark protocol](docs/benchmark_protocol.md) for execution switches,
scoring, storage, and thesis interpretation.

## Configuration

| File | Purpose |
| --- | --- |
| Notebook 02 setup parameters | Synthesis matrix, noise, prompts, 100,000-call budget, timeout and recovery policies. Worker capacity is automatic. |
| Notebook 03 setup parameters | Benchmark schedule (instances 2–21), 20 trials, 100,000-call budget, timeout and baseline algorithms. |
| `configs/problems.toml` | BBOB problem descriptions and groupings. |
| `configs/llms.toml` | Available local-model presets. |
| `.env` | Credentials and infrastructure settings. Choose the synthesis provider and model in notebook 02. |

The default synthesis matrix covers BBOB functions 1, 8, 11, 15, and 21 across
2D, 10D, and 50D; clean and heteroscedastic-noise conditions; explicit and
implicit prompts; and several prompt strategies.

## LLM providers and local server

The LLM client supports configured providers, including OpenAI-compatible APIs
and local model servers. To use the bundled `llama.cpp` workflow:

```bash
bash scripts/env.sh
bash scripts/llm.sh start
```

Use `bash scripts/llm.sh` for the available model-server and model-download
commands. See [model configuration](docs/configuration/model_configuration.md)
for provider settings and presets.

## Persistence, recovery, and maintenance

- SQLite metadata is stored at `data/db.sqlite3` by default.
- Generated candidate source files and evolution checkpoint state are stored
  beneath `data/`.
- Synthesis checkpoints support warm-starting interrupted experiments; completed
  sessions clean up their checkpoint archive.
- Benchmark traces and analysis outputs are written under `results/`.

Manage the database or migration state with:

```bash
bash scripts/db.sh
bash scripts/db.sh upgrade
```

Destructive database commands (`clear`, `reset`, and `rollback`) create an
integrity-checked timestamped `.bak` beside the database before making changes.
When available, `lsof` also checks for open connections. Only `reset` requires
`lsof`, because it deletes the database file; `clear` preserves the schema and
uses a SQLite write transaction. Stop notebook kernels and workers first.
`both` pauses for review before applying its generated migration.

Clean generated artifacts and logs with:

```bash
bash scripts/clean.sh
```

Artifact cleanup removes only generated code and evolution state; it preserves
IOH logs, the database, and benchmark results. Log cleanup is a separate command
and refuses to remove logs while the recorded model server is running.

## Project layout

```text
src/
  evolution/       LLM-driven algorithm synthesis: domain rules, campaigns,
                   LLaMEA adapter, prompt construction,
                   and synthesis persistence
  benchmark/       champion/baseline evaluation, trace processing, ECDF and
                   statistical analysis services
  shared/          shared BBOB/noise mathematics, objective capabilities, SQLite,
                   IOH adapters, and guarded algorithm execution
notebooks/         interactive research workflow and figure/report presentation
configs/           synthesis, benchmark, problem, and LLM settings
data/              SQLite database, generated code, and checkpoints
results/           benchmark traces, tables, and figures
scripts/           environment, model-server, database, and cleanup helpers
tests/             unit and integration tests
docs/              architecture and methodology documentation
```

## Testing and quality checks

```bash
uv run pytest
uv run ruff check .
```

If Poe the Poet is installed, the equivalent project tasks are `poe test`,
`poe lint`, and `poe check`.

## Further documentation

Start with the [documentation map](docs/README.md) for architecture, recovery,
evaluation and model configuration. For notebook selection and figure exports,
see the [analysis workflow guide](notebooks/analysis/README.md).

For development with Codex, use the [workflow and prompt library](.codex/workflow/README.md).
It contains agent roles, reusable prompts and a task template, separate from the
application documentation.

For reviewed, backed-up removal of repeated synthesis records, use the
[maintenance notebook](notebooks/maintenance/cleanup_synthesis_duplicates.ipynb).
It defaults to preview-only; see the [maintenance guide](notebooks/maintenance/README.md).
