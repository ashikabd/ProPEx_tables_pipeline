# ProPEx: PGx Data Pipeline (UGenome)

Automates ingestion and processing of pharmacogenomics data from CPIC, PharmVar and ClinVar. It builds four tables (allele, gene, diplotype, phenotype), diffs them against the previous run, and writes CSV and XLSX outputs.

**Only CPIC, PharmVar and ClinVar APIs are permitted as data sources.** The one exception is the local `legacy/` fallback, which only fills cells that are still N/A. Its sign-off status: _<add name/date>_.

## Setup

Developed on Python 3.13.

```powershell
pip install -r requirements.txt
pip install -r requirements-test.txt   # only needed to run tests
```

## Running

Run from the project root (output paths are relative):

```powershell
python propex_tests\propex_pipeline.py            # normal run (skips if source versions unchanged)
python propex_tests\propex_pipeline.py --force    # run even if versions are unchanged
python propex_tests\propex_pipeline.py --anomaly-threshold 0.3   # abort if >30% of rows change (default 0.5)
```

Tests:

```powershell
python -m pytest propex_tests
```

## Environment variables

Set per session in PowerShell, e.g. `$env:PHARMVAR_API_KEY = "..."`.

| Variable | Purpose |
|---|---|
| `PHARMVAR_API_KEY` | PharmVar API key (requests may return 401 without it) |
| `NCBI_API_KEY` | Raises the NCBI/ClinVar rate limit (recommended) |
| `PROPEX_REVIEWER_EMAIL` | Reviewer identity recorded at Checkpoint 1 |
| `PROPEX_CHECKPOINT_AUTO` | `APPROVE`, `RECOVER` or `REJECT` to skip the interactive Checkpoint 1 prompt |
| `PROPEX_LEGACY_DIR` | Folder holding legacy `gene-table.csv` / `allele-table.csv` (default `legacy`) |
| `PROPEX_EMAIL_RECIPIENTS` | Comma-separated completion-email recipients (email is currently a stub) |
| `GITHUB_TOKEN`, `GITHUB_REPO` | Auto-create a GitHub Issue on Phase 2 validation failure (`owner/name`); skipped if unset |
| `PROPEX_DEBUG_GENE` | Gene symbol to dump the raw PharmVar response for (debugging) |

## Pipeline flow

Phase 0 version check → Phase 1 ingestion → Phase 2 validation → Checkpoint 1 (console APPROVE / RECOVER / REJECT) → Phase 3 diff → Phase 4 outputs (CSV + XLSX + update-only CSV) → Phase 5 git staging → Checkpoint 2 sign-off.

## Folder layout

```
propex_tests/propex_pipeline.py   Main pipeline script (Phases 0, 1, 4 and the orchestration live here)
pipeline/                         checkpoint1, phase2, phase3, plus stubs: phase5, checkpoint2
propex_tests/                     pytest suite
legacy/                           Local fallback CSVs (PyPGx-derived) for cells still N/A
propex_output/latest/             Current CSV/XLSX outputs and *_updates.csv
propex_output/archive/<date>/     Dated copies of every run (git-ignored)
propex_output/run_manifest.json   Record of the last run (git-ignored)
scripts/                          One-off diagnostic scripts
DRY_RUN_ANALYSIS.md               Historical, outdated
```

## Status

**Working:** Phases 0 to 4, Checkpoint 1 (console), update-only CSVs for all four tables, optional GitHub issue on validation failure.

**Stubbed / not built:** Phase 5 (staging branch, commit, lock, email) and Checkpoint 2 sign-off are stubs. Checkpoint 1 is console-only (spec says email-driven). The manifest has no `_dataset_cache` field. Versions are normalised with a custom function, not `packaging.version`.

**Known data gaps:** gene-table exon coordinates, RefAllele and default alleles are largely N/A. CPIC, PharmVar and ClinVar don't provide them, so this is a spec issue to escalate. `ActivityScore` is N/A for genes CPIC scores qualitatively.