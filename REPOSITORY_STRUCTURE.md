# Repository Structure

The project repository root is currently `atlas/` inside the provided workspace. The folder itself could not be renamed during this task because a process holds it open; no duplicate copy was created. `ATLAS-YUBI-PS5/` is the intended submission folder name once that lock is released. The repository has one source tree and one test tree.

```text
atlas/                         # single project root
├── README.md                  # project overview and reproducible commands
├── SUBMISSION.md              # eight-section Yubi submission (<=800 words)
├── BENCHMARK_REPORT.md        # measured evidence and explicit gaps
├── FINAL_SUBMISSION_CHECKLIST.md
├── REPOSITORY_STRUCTURE.md
├── pyproject.toml             # package metadata and entry point
├── requirements.lock          # pinned Python 3.11 dependency set
├── .gitignore                 # local environments, secrets, data and artifacts
├── config/                    # settings, compliance/risk rules, stress scenarios
├── src/atlas/                 # all ATLAS Python application source
│   ├── agents/ audit/ backtest/ compliance/ dashboard/
│   ├── execution/ market_data/ risk/ stress/
│   └── domain models, CLI, config and money primitives
├── tests/                     # pytest unit, integration and adversarial tests
├── docs/                      # architecture, decisions, audit, risk and phase docs
├── notes/                     # source/data quality notes; not raw market files
└── data/                      # local source/processed/demo data; excluded by policy
```

`data/raw/`, `data/processed/`, dashboard databases and generated runs are local-only and ignored by Git. `config/` holds shareable configuration without credentials. `docs/` contains one copy of each existing design and verification document; `PROGRESS.md` and `TEST_REPORT.md` remain at the root for release-status visibility. `references/` and workspace guidance stay outside this project root. No architecture diagram was created.
