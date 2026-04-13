# Indian options OI tracker (Streamlit, local-first)

Polls NSE India option-chain JSON for up to **5 stocks** in one session, keeps minute-level snapshots of open interest (OI) within configured strike bands, and shows per-strike OI deltas as writer-flow shorthand (coming/leaving).

## Disclaimer

This tool is for **education and research only**. It is **not** investment advice.

- NSE data is accessed via **unofficial** endpoints; they may change, rate-limit, or block requests without notice.
- Open interest reflects positioning and liquidity; it does **not** predict prices. Scenario labels are **heuristic interpretations** you can tune—treat them as hypotheses, not forecasts.

## Setup

From the folder that contains `pyproject.toml` (clone path may differ):

```bash
cd C:\Users\jainr\Documents\Projects\OI
python -m venv .venv
.venv\Scripts\activate
```

Install the package in editable mode **with dev tools (pytest)**. On **Windows PowerShell**, unquoted `.[dev]` is parsed as a wildcard and breaks; use one of these:

```powershell
# Option A — quotes around the whole target (recommended)
python -m pip install -e ".[dev]"

# Option B — no brackets: install base then dev deps
python -m pip install -e .
python -m pip install pytest
```

If you still see **No such file or directory**, you are not in the project root — `dir pyproject.toml` should list the file.

## Run the UI

```bash
streamlit run src/oi_tracker/app.py
```

## Iteration 1 features

- Multi-stock watchlist (max 5) with **Add stock** / **Remove** and per-stock enable toggle.
- Local persistence:
  - snapshots in `data/snapshots.db`
  - watchlist config in `data/watchlist.json`
- Sequential polling using one shared NSE session with configurable:
  - auto-poll interval (`30-300s`)
  - inter-stock gap (`0.5-5.0s`) to reduce NSE throttling.
- Writer-flow view by strike:
  - `dCE_OI` / `dPE_OI` vs previous poll
  - top strikes where call/put OI increased or decreased most.

## Smoke test (single fetch, no UI)

```bash
oi-fetch-smoke RELIANCE --type Equity
```

## Data

SQLite snapshots are stored under `data/snapshots.db` by default (created on first run).
