# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

PROTzilla is a browser-based tool for downstream proteomics mass spectrometry analysis. It combines a Django/Python backend with a React/TypeScript frontend, allowing non-programmers to run multi-step analysis workflows through a web UI or CLI.

## Development Environment

The recommended dev setup uses Docker:

```bash
docker compose up vite          # Start backend (Django) + frontend (Vite) dev servers
docker compose up vite --build  # Rebuild containers first
docker compose up storybook     # Start Storybook for frontend component exploration
```

- Frontend dev server: http://localhost:5173
- Django backend: http://localhost:8000

For VS Code debugging: use "Python Debugger: Remote Attach" (port 5678).

## Commands

### Backend

```bash
# Tests
export PYTHONPATH=.
pytest --cache-clear --cov=. --cov-report term-missing backend/tests/
pytest backend/tests/path/to/test_file.py::test_function  # single test

# Formatting & linting (run from project root)
python -m black .
python -m isort .
python -m autoflake --in-place --remove-all-unused-imports --remove-unused-variables \
  --expand-star-imports --ignore-init-module-imports $(git ls-files '*.py')
```

Pre-commit hooks (autoflake, isort, black) are configured in `backend/.pre-commit-config.yaml`.

### Frontend (inside `frontend/`)

```bash
pnpm test           # Run tests (Vitest)
pnpm lint           # ESLint
pnpm typecheck      # TypeScript type check
pnpm format         # Prettier format
pnpm test-format    # Check formatting
pnpm build          # Production build
```

### CLI Runner

```bash
python runner_cli.py <workflow_name> <file_input_map.yaml>
```

## Architecture

### Backend (`backend/`)

The core abstraction is a **workflow** of sequentially executed **steps**. Steps are organized into four categories:

1. **Importing** – loads MS data, peptides, FASTA, metadata
2. **Data Preprocessing** – filtering, normalization, imputation, transformation, outlier detection
3. **Data Analysis** – differential expression, clustering, classification, dimension reduction, PTM analysis
4. **Data Integration** – enrichment analysis (GO, GSEA), UniProt database queries

Key execution classes:
- `protzilla/run.py` – represents a single analysis run; owns the current data state
- `protzilla/runner.py` / `runner_cli.py` – orchestrates sequential step execution
- `protzilla/steps.py` – base classes for all step types
- `protzilla/all_steps.py` – step registry mapping names to implementations
- `protzilla/methods/` – step parameter definitions per category

Each analysis module (e.g., `data_preprocessing/normalisation.py`) exposes plain functions that accept/return pandas DataFrames. The `methods/` layer wraps these with parameter schemas consumed by both the UI and CLI.

Django views in `main/views.py` expose the backend as a REST API; run results and workflows are stored under `backend/user_data/`.

### Frontend (`frontend/src/`)

- `app/` – routing and top-level layout
- `components/` – React UI components (MUI-based)
- `hooks/` – custom React hooks
- `models/` – TypeScript interfaces mirroring backend data structures
- `theme/` – MUI theme configuration

State management uses MobX. Workflow visualization uses XYFlow (node graph). Charts use Plotly.js.

### CI

- **Backend CI** (`.github/workflows/backend_ci.yml`): triggers on `dev` push or PRs touching `backend/`; runs black check, autoflake, pytest with coverage.
- **Frontend CI** (`.github/workflows/frontend_ci.yml`): triggers on `dev` push or PRs touching `frontend/`; runs format check, typecheck, lint, tests, build.