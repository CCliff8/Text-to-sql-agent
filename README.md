# Text-to-SQL Analyst Agent

Ask questions about your data in plain English. The agent reads the schema, writes SQL, runs it in a sandbox, fixes its own errors, and answers with a table, a chart and the SQL behind it. It works on **any DuckDB database** (your own CSV, Parquet or JSON files, or an existing `.duckdb` file) and ships with the TPC-H benchmark as a ready-made demo.

**Stack:** Python · FastAPI (SSE streaming) · DuckDB · Anthropic Claude (Haiku 4.5 + Sonnet 4.6) · React 19 · Vite · Tailwind v4 · Recharts

---

## Features

- **Cost-aware routing:** a heuristic router sends simple questions to Haiku and complex ones to Sonnet. If Haiku has not finished within 4 turns, the same conversation escalates to Sonnet.
- **Self-correcting loop:** the schema is already in the prompt (and prompt-cached). The agent calls `run_sql` or `sample_table` and retries failed queries, up to 5 errors.
- **Sandboxed SQL:** one `SELECT`/`EXPLAIN` per query, read-only connection, external access disabled, 15 s timeout, 100-row cap.
- **Answer verification:** numbers in the answer are cross-checked against the query result, and the UI warns when any can't be matched.
- **Live UI:** streamed progress, follow-up questions ("and for 1996?"), results table, bar chart, CSV export, copyable SQL, and a "how I got this" trace.
- **Cost tracking:** every response includes token usage and an estimated `cost_usd`.
- **Evals and tests:** a 40-case benchmark with gold SQL, plus 164 pytest tests and CI.

## How it works

```
question ──► router.py ──► agent.py (tool loop) ──► tools.py ──► your DuckDB file
             Haiku / Sonnet   run_sql, sample_table   sandbox       any dataset
                              │                                     
                              └─► verify.py: check numbers ──► answer + table + chart
```

| File | Role |
|---|---|
| `api.py` | FastAPI: `POST /ask`, `POST /ask/stream` (SSE), `GET /config` |
| `agent.py` | Tool loop, routing, escalation, caching, usage and cost |
| `router.py` | Complexity classifier |
| `tools.py` | Tool definitions and sandboxed SQL execution |
| `verify.py` | Answer-vs-result number check |
| `config.py` | Models, limits, pricing, suggestions (single source of truth) |
| `dataset.py` | Per-database notes, name and example questions for the prompt and UI |
| `db_setup.py` | Loads TPC-H, or imports your own CSV / Parquet / JSON files, into DuckDB |
| `evals.py`, `compare_runs.py` | Benchmark runner and before/after comparison |
| `frontend/` | React app (`components/`, `lib/` for SSE client, formatting, SQL highlighter) |

## Quick start

Requires Python 3.9+, Node 18+ and an [Anthropic API key](https://console.anthropic.com).

```bash
git clone https://github.com/CCliff8/Text-to-sql-agent.git
cd Text-to-sql-agent

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # then set ANTHROPIC_API_KEY=sk-ant-...
python db_setup.py            # demo data: TPC-H, one-off, ~27 MB, needs network for DuckDB's tpch extension
                              # (or skip it and use your own data, see below)

cd frontend && npm install && cd ..
```

Run two terminals:

```bash
python3 -m uvicorn api:app --port 8000 --reload     # backend (repo root)
cd frontend && npm run dev                          # frontend
```

Open <http://localhost:5173>.

## Where things live

All paths are relative to the repository root (the folder you cloned):

| Path | What it is | In git? |
|---|---|---|
| `api.py`, `agent.py`, `tools.py`, `dataset.py`, `db_setup.py`, `config.py` | Backend | yes |
| `frontend/` | React app | yes |
| `tests/`, `test_cases.json` | Test suite and the TPC-H eval cases | yes |
| `.env` | Your API key and settings (copy from `.env.example`) | no, git-ignored |
| `tpch.duckdb` | The TPC-H demo database, created by `python db_setup.py` | no, git-ignored |
| `*.duckdb` | Any database you build or point `DATABASE_PATH` at | no, git-ignored |
| `eval_results_*.json` | Output of `python evals.py` | no, git-ignored |

## Configuration

Defaults live in `config.py`. Override them in `.env`:

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | none | Required |
| `HAIKU_MODEL` / `SONNET_MODEL` | Haiku 4.5 / Sonnet 4.6 | Swap model versions |
| `DATABASE_PATH` | `tpch.duckdb` | The DuckDB file to query ([your own data](#using-your-own-dataset)) |
| `DATASET_NAME` | file name | Name shown in the UI |
| `DATASET_NOTES_FILE` | none | Text added to the prompt about your data |
| `DATASET_SUGGESTIONS_FILE` | none | JSON list of example questions for the UI |
| `SCHEMA_PROMPT_MAX_CHARS` | `20000` | Larger schemas are sent as a table outline and read on demand |
| `QUERY_TIMEOUT_S` | `15` | Per-query timeout |
| `DUCKDB_MEMORY_LIMIT` / `DUCKDB_THREADS` | `1GB` / `2` | DuckDB resources |
| `RATE_LIMIT_PER_MIN` | `20` | Per-IP limit, `0` disables |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated |

## Security

- SQL runs on a read-only DuckDB connection with external access disabled (no `read_csv`, `glob` or HTTP) and a locked configuration.
- The API rate-limits per IP, caps question length (500 chars) and never returns internal error text.
- **There is no authentication.** Every request spends API credits, so keep it local or put it behind an authenticating reverse proxy.

## Using your own dataset

The query loop is dataset-agnostic. Only the database file changes.

**1. Get your data into DuckDB.** Pick one:

```bash
# CSV / TSV / Parquet / JSON files or folders: one table per file, named after the file
python db_setup.py import path/to/folder --db shop.duckdb

# or use a DuckDB file you already have: no import needed
```

**2. Point the agent at it** in `.env`, then restart the backend:

```
DATABASE_PATH=shop.duckdb
```

Tables, views and other schemas are picked up automatically, the UI shows the database name, and the schema goes into the prompt. For databases with many tables the prompt carries a table outline and the agent reads columns on demand (`SCHEMA_PROMPT_MAX_CHARS`).

**3. Tell the agent what the data means (recommended).** The agent also generates notes from the database itself (row counts, declared keys, columns shared between tables), but your own notes make answers noticeably better. Put them in `shop.notes.md` next to the database (or set `DATASET_NOTES_FILE`):

```
Amounts are in euro cents. Orders with status 'X' are cancelled and must be excluded from revenue.
sales.customer_id joins customers.id. The fiscal year starts in April.
```

Optional: `shop.suggestions.json` (or `DATASET_SUGGESTIONS_FILE`) sets the example questions on the home screen:

```json
[{"label": "Top products", "q": "What are our top 5 products by revenue?"}]
```

**4. Evaluate it (optional).** Write cases in the same format as `test_cases.json` (a question, an expected answer, a `match_type` and a gold SQL query) and run `python evals.py --cases shop_cases.json`.

The built-in routing heuristics (`router.py`) look at the wording of the question, not the data, so they apply to any dataset. The TPC-H demo is detected automatically and keeps its hand-written notes.

---

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The suite covers the sandbox, router, verifier, agent loop (with a scripted fake client), API, and eval harness. One test runs every gold query in `test_cases.json` against your local `tpch.duckdb`. CI runs pytest on Python 3.9 and 3.12, plus frontend lint and build.

## Evaluations

40 cases across categories. A case passes only if the **answer text** matches **and** at least one query the agent ran returns the same rows as the gold SQL, so a lucky number doesn't count.

```bash
python evals.py                    # full suite, 4 workers, temperature 0
python evals.py q001 q002          # specific cases
python evals.py --runs 3           # repeat to find flaky cases
python evals.py --workers 1 -v     # sequential, verbose
python compare_runs.py eval_results_before.json eval_results_after.json
```

Reports break accuracy down by category and router decision (Haiku vs Sonnet) and include real cost per question. Run it once to measure your own numbers, since prices in `config.py` are estimates.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "The database has not been set up yet" | `python db_setup.py` |
| "API key is missing or invalid" | Check `ANTHROPIC_API_KEY` in `.env`, restart backend |
| Frontend network errors | Backend must be running on port 8000 |
| Queries time out | Raise `QUERY_TIMEOUT_S` or ask a narrower question |

## License

See [LICENSE](LICENSE).
