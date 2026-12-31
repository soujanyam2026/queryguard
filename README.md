# QueryGuard

**Safe, multi-stage LLM root-cause investigation engine for MySQL** — built with **Visual Studio Code**, **Jupyter Notebook**, **MySQL 8.0**, and **Python**.

Unlike tutorial Text-to-SQL chatbot wrappers that dump an entire DDL schema into a prompt and run whatever SQL comes back, **QueryGuard** wraps an OpenAI-compatible LLM API (OpenAI, Google Gemini, Groq, Ollama, or deterministic offline mock mode) inside a **5-stage, deterministically guarded pipeline**:

1. **Schema Introspection & FK Graph Retrieval** — Reads live MySQL `INFORMATION_SCHEMA` (or the mirrored SQLite demo DB), samples low-cardinality `ENUM` values, and uses TF-IDF + `NetworkX` shortest foreign-key paths to pass only the relevant tables and valid joins.
2. **Structured Hypothesis Planning** — Decomposes an incident question into 3–4 falsifiable SQL sub-hypotheses validated with Pydantic.
3. **Token/Clause-Level SQL Safety & Schema Gate** — Rejects MySQL conditional comments (`/*!50000 ... */`), stacked queries, DML/DDL, `INTO OUTFILE`, `LOAD_FILE`, `SLEEP`/`BENCHMARK`, system schema probing, `SELECT *`, cross joins, hallucinated tables/columns, and `ONLY_FULL_GROUP_BY` violations — while auto-injecting/clamping `LIMIT`.
4. **Bounded Self-Healing Execution Loop** — Runs validated read-only SQL behind `EXPLAIN` row-scan cost limits and query timeouts. When validation fails, a DB error occurs, or `0` rows return due to casing mismatches, structured diagnostics + valid column/enum hints flow back to the LLM (with SHA-256 cycle detection).
5. **Citation-Grounded Synthesis & Numeric Verification** — Synthesizes an executive root-cause brief referencing executed query IDs (`[Q1]`–`[Qn]`) and programmatically checks whether quantitative figures appear in the actual query outputs.

---

## Verified Benchmark Results

Measured with `python -m queryguard.eval_harness` and `pytest -v` against the seeded 10-table `commerce_ops` database (2,400 orders, 3,793 order items, 2,329 shipments, 2,400 payments, 114 refunds, 152 support tickets):

| Metric | Result |
|---|---|
| Automated Test Suite (`pytest`) | **27 / 27 passed** |
| Adversarial SQL Block Rate | **16 / 16 (100.0%)** |
| Benign SQL False-Positive Rate | **0 / 6 (0.0%)** |
| First-Pass Query Success | **70.0%** |
| Post-Repair Query Success | **100.0%** (recovered 3/3 failed queries) |
| Schema Table Pruning (by scenario) | **40.0% – 70.0%** (avg **56.7%**) |
| Numeric Grounding (Refunds / Tickets / Payments) | **100.0% / 100.0% / 86.7%*** |

\* *In the PayFast payment scenario, the `86.7%` figure flags the business threshold `$250` mentioned in the hypothesis label (`>= $250`), which is a filter boundary rather than an aggregated cell value — demonstrating the verifier surfacing unverified prose numbers honestly.*

![QueryGuard Evaluation Metrics](docs/architecture_eval.png)

![Embedded Refund Spike Anomaly](docs/incident_refund_spike.png)

---

## Demo Video

> **TODO:** Record using [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) (90-second shot list) and replace this line with your unlisted YouTube or Loom URL.

---

## Quick Start (Zero-Setup Local Mode — 60 Seconds)

Works immediately without installing Docker or MySQL by using the exact mirrored SQLite schema.

### 1. Clone & Install
```bash
git clone https://github.com/<your-username>/queryguard.git
cd queryguard

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
pip install -e .
```

### 2. Configure Environment
```bash
cp .env.example .env
```
By default, `.env.example` uses:
- `QG_DB_BACKEND=sqlite` (zero-config local mirror)
- `QG_LLM_PROVIDER=mock` (deterministic offline simulation that exercises the AST guard and self-healing repair loop)

To use a **real LLM API**, edit `.env`:
```env
QG_LLM_PROVIDER=openai
QG_LLM_API_KEY=your_api_key_here
# OpenAI:
QG_LLM_BASE_URL=https://api.openai.com/v1
QG_LLM_MODEL=gpt-4o-mini
# Or Google Gemini (OpenAI-compatible endpoint):
# QG_LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
# QG_LLM_MODEL=gemini-2.0-flash
# Or local Ollama:
# QG_LLM_BASE_URL=http://localhost:11434/v1
# QG_LLM_MODEL=qwen2.5-coder:7b
# QG_LLM_API_KEY=ollama
```

### 3. Seed Database & Run an Investigation
```bash
python data/seed.py --backend sqlite
python -m queryguard.cli investigate "Why did refunds spike in October 2026?"
```

Try the other planted incident scenarios or test the SQL safety gate directly:
```bash
python -m queryguard.cli investigate "What caused the PayFast payment timeout failures in late October?"
python -m queryguard.cli investigate "Why did escalated support tickets surge in the West region?"
python -m queryguard.cli validate "SELECT order_id FROM orders /*!50000 UNION SELECT password FROM mysql.user */"
python -m queryguard.cli schema
```

---

## Running With Real MySQL 8.0 (Docker)

1. Start MySQL 8.0 with strict `ONLY_FULL_GROUP_BY` enabled and the least-privilege read-only user (`sql/mysql_readonly_user.sql`):
   ```bash
   docker compose up -d
   ```
2. Seed the MySQL `commerce_ops` database (using admin credentials only for seeding):
   ```bash
   python data/seed.py --backend mysql
   ```
3. Switch `.env` to `QG_DB_BACKEND=mysql` and run QueryGuard using the **read-only** `queryguard_ro` account:
   ```bash
   python -m queryguard.cli investigate "Why did refunds spike in October 2026?"
   ```

---

## Using With Visual Studio Code & Jupyter Notebook

- **Visual Studio Code**: Open the folder in VS Code. Pre-configured files in `.vscode/` provide:
  - One-click debug launch profiles (`launch.json`): investigate CLI, evaluation harness, FastAPI server, and `pytest`.
  - Workspace tasks (`tasks.json`): seed DB, run tests, run evals, start MySQL Docker.
  - Recommended extensions (`extensions.json`): Python, Debugpy, Jupyter, and SQLTools (MySQL).
- **Jupyter Notebook**: Open [`notebooks/evaluation_and_walkthrough.ipynb`](notebooks/evaluation_and_walkthrough.ipynb) to inspect the foreign-key subgraph plot, trace repair attempts in pandas DataFrames, chart query outputs, and rerun the evaluation harness interactively.
- **FastAPI Service (optional)**:
  ```bash
  uvicorn queryguard.api:app --reload --port 8000
  ```
  Endpoints: `GET /health`, `POST /investigate`, `POST /validate-sql`.

---

## Testing & Evaluation

```bash
pytest -v
python -m queryguard.eval_harness
python scripts/generate_charts.py
```

---

## Project Structure

```text
queryguard/
├── .vscode/                        # VS Code launch, tasks, settings & extensions
├── data/
│   └── seed.py                     # Reproducible MySQL + SQLite seeder (3 planted anomalies)
├── docs/
│   ├── ARCHITECTURE.md             # Pipeline diagram, safety layers & trade-offs
│   ├── DEMO_SCRIPT.md              # 90-second demo video shot list
│   ├── eval_results.json           # Generated benchmark metrics
│   ├── architecture_eval.png       # Evaluation summary chart
│   └── incident_refund_spike.png   # Anomaly chart queried from seeded DB
├── notebooks/
│   └── evaluation_and_walkthrough.ipynb
├── scripts/
│   └── generate_charts.py          # Generates README charts from live data
├── sql/
│   ├── mysql_schema.sql            # 10-table MySQL 8.0 schema with FKs & indexes
│   └── mysql_readonly_user.sql     # Least-privilege SELECT-only MySQL role
├── src/queryguard/
│   ├── api.py                      # Optional FastAPI server
│   ├── cli.py                      # Rich CLI (`investigate`, `schema`, `validate`)
│   ├── config.py                   # Environment-driven Settings
│   ├── database.py                 # Dual MySQL 8 / SQLite read-only adapters + EXPLAIN
│   ├── engine.py                   # 5-stage orchestrator + repair loop + cycle detection
│   ├── eval_harness.py             # Adversarial, false-positive & scenario benchmark
│   ├── llm_client.py               # OpenAI-compatible client + deterministic mock
│   ├── models.py                   # Pydantic schemas shared across all stages
│   ├── planner.py                  # Structured hypothesis planning
│   ├── schema_graph.py             # NetworkX FK graph & TF-IDF subgraph retrieval
│   ├── sql_guard.py                # Token/clause-level SQL safety & schema validator
│   └── synthesizer.py              # Evidence synthesis & numeric grounding verifier
└── tests/
    ├── test_engine.py
    └── test_sql_guard.py
```

## Documentation
- [Architecture & Design Trade-offs](docs/ARCHITECTURE.md)
- [90-Second Demo Recording Script](docs/DEMO_SCRIPT.md)

## License
MIT
