# WoredaLink

WoredaLink is an Ethiopia-focused geographic entity resolution project. It helps compare administrative place names and codes in incoming datasets with an OCHA administrative reference, while keeping the original source information and matching evidence available for review.

The current source package contains a candidate generator, a conservative rule-based assessment engine, a resolver service, a FastAPI API, and a plain HTML/CSS/JavaScript web interface.

## Current capabilities

- Retrieves possible OCHA administrative-entity candidates using exact names, exact codes, and fuzzy name similarity.
- Uses administrative parent and grandparent information as supporting matching evidence.
- Automatically returns `SAME_ENTITY` only when the resolver finds one candidate with exact name and code evidence and the supplied administrative context agrees.
- Leaves insufficient or ambiguous cases as `UNRESOLVED` rather than treating other candidates as proven different entities.
- Can return nearby HDX populated-place context when coordinates are supplied. Geographic proximity is supporting context only; it is not used as proof of identity.
- Exposes a single-place lookup and CSV/XLSX file-matching interface.
- Provides `/health`, `/stats`, and `/resolve` API endpoints.

Candidate retrieval scores are ranking heuristics, not probabilities. The current resolver does not automatically classify `DIFFERENT_ENTITY` or `HISTORICAL_RELATIONSHIP`. Historical links can be included in candidate details, but require review.

## Project structure

```text
WoredaLink/
├── api/                    # FastAPI application
├── backend/
│   ├── matching/           # Candidate generation, assessment, resolver
│   ├── ingestion/          # Reserved for source ingestion modules
│   ├── geography/          # Reserved for geography utilities
│   └── integration/        # Reserved for source integration modules
├── frontend/               # Browser interface
│   └── web/                 # HTML, CSS, and JavaScript
├── tests/                  # Lightweight unit tests
├── notebooks/              # Sanitized, shareable notebooks only
├── data/
│   ├── raw/                # Local source data (not tracked)
│   ├── reference/          # Local reference database (not tracked)
│   └── processed/          # Local processed data (not tracked)
├── reports/                # Local reports and model artifacts (not tracked)
├── requirements.txt
├── pyproject.toml
└── .gitignore
```

The `ingestion`, `geography`, and `integration` directories are placeholders; their implementation was not included in the source files supplied for this initial repository setup.

## Data required to run the application

Datasets and database files are deliberately excluded from this repository. The current code expects the following local files relative to the repository root:

```text
data/reference/woredalink_stage2.db
data/processed/hdx_populated_places_ocha_context.parquet
```

The SQLite database is required by the API and interface. The HDX Parquet file is optional; without it, spatial-context results will be empty. Do not commit the database, source datasets, uploaded spreadsheets, or outputs to GitHub.

## Installation

Use Python 3.10 or newer. From the repository root:

```bash
python -m venv .venv
```

Activate the environment, then install dependencies:

```bash
pip install -r requirements.txt
```

## Run the website and API

After placing the required local database in `data/reference/`:

```bash
uvicorn api.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser. The HTML, CSS, and JavaScript frontend is served by FastAPI from the same origin, so no separate CORS setup is needed.

The current website supports dashboard statistics, API health status, and single-place resolution. Batch file matching and two-file comparison are shown as not yet connected because the current FastAPI backend does not expose those workflows.

## Run the API

```bash
uvicorn api.main:app --host 127.0.0.1 --port 8000
```

Useful endpoints:

- `GET /health`
- `GET /stats`
- `POST /resolve`

**Important:** `/resolve` defaults to `persist: true`, which stores submitted source records and matching evidence in the local SQLite database. Set `persist` to `false` for a read-only lookup. This API is an early-stage project interface, not a hardened public service; do not expose it publicly without authentication, rate limiting, and appropriate data-handling controls.

## Run matching from Python

The candidate-generation and assessment steps can be called directly after the source records and OCHA reference entities have been imported into the local database:

```python
from backend.matching.candidate_generator import run_candidate_generation
from backend.matching.assessment_engine import assess_candidates

DB_PATH = "data/reference/woredalink_stage2.db"

print(run_candidate_generation(DB_PATH))
print(assess_candidates(DB_PATH))
```

The assessment engine removes and recalculates only decisions made by its own rules version, preserving decisions made by other reviewer types.

## Tests

Run the lightweight unit tests with:

```bash
pytest
```

These tests cover normalization helpers only. Full database matching and API integration tests require the local data files, which are not included here.

## Data and evaluation limitations

- Candidate generation finds plausible candidates; it does not establish identity by itself.
- Fuzzy similarity and retrieval scores are not calibrated probabilities.
- A populated place and its containing administrative unit are different entity types; spatial proximity must not be treated as an entity match.
- Human review and independent evaluation are still needed to measure match accuracy reliably.
- Experimental model artifacts and the original notebook with saved outputs are not included in this source-only repository snapshot.

## Push from Google Colab to GitHub

See [`tools/README.md`](tools/README.md) for the Colab uploader. It uses a GitHub token saved in Colab Secrets and uploads only the selected source files.

## Repository hygiene

`.gitignore` excludes databases, Parquet/CSV/Excel datasets, model artifacts, notebook checkpoints, local outputs, virtual environments, and secrets. Keep credentials in environment variables or a secrets manager; never commit tokens or `.env` files.
