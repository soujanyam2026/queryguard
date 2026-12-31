# QueryGuard Architecture

QueryGuard replaces brittle single-shot Text-to-SQL chatbot wrappers with a **5-stage, deterministically guarded investigation pipeline** designed for real relational schemas in MySQL 8.0 (and mirrored in SQLite for zero-setup testing).

## End-to-End Pipeline

```mermaid
flowchart TD
    Q["Natural-Language Incident Question"] --> S1["Stage 1: Schema Introspector & FK Graph Retrieval\n(database.py + schema_graph.py)"]
    S1 --> S2["Stage 2: Structured Hypothesis Planner\n(planner.py + llm_client.py)"]
    S2 --> S3["Stage 3: Token/Clause SQL Safety & Schema Gate\n(sql_guard.py)"]
    S3 -->|"Blocked (violation codes)"| R["Bounded Self-Healing Repair Loop\n(max_retries=3, SHA-256 cycle detection)"]
    S3 -->|"Allowed + LIMIT enforced"| E["EXPLAIN Row-Scan Cost Guard"]
    E -->|"Exceeds max_explain_rows"| R
    E -->|"Within budget"| S4["Stage 4: Read-Only DB Execution\n(MySQL MAX_EXECUTION_TIME / SQLite mode=ro)"]
    S4 -->|"DB Error or 0 Rows + Enum Hints"| R
    R --> S3
    S4 -->|"Results [Q1..Qn]"| S5["Stage 5: Citation-Grounded Synthesis\n& Numeric Verifier (synthesizer.py)"]
    S5 --> OUT["InvestigationReport (CLI / JSON / API / Notebook)"]
```

## Key Design Decisions

### 1. Schema Subgraph Retrieval Instead of Prompt Dumping
- `database.py` introspects live MySQL `INFORMATION_SCHEMA` (`TABLES`, `COLUMNS`, `KEY_COLUMN_USAGE`) or SQLite `PRAGMA` metadata, including row-count estimates and low-cardinality `ENUM`/categorical sample values.
- `schema_graph.py` builds a `NetworkX` undirected foreign-key graph and scores tables using sublinear TF-IDF with domain synonym expansion.
- Shortest FK paths (`nx.shortest_path`) connect top-scoring seed tables so the LLM receives valid join conditions and skips unrelated tables.

### 2. Defense-in-Depth SQL Safety Gate (`sql_guard.py`)
Rather than trusting a single regex or LLM system prompt, QueryGuard enforces **five independent layers**:
1. **Least-privilege DB credentials**: `sql/mysql_readonly_user.sql` grants only `SELECT` and caps `MAX_USER_CONNECTIONS`; MySQL sessions also run `SET SESSION MAX_EXECUTION_TIME` and `SET TRANSACTION READ ONLY`.
2. **Pre-strip conditional comment rejection**: Blocks `/*!50000 ... */` MySQL executable comments before stripping normal comments.
3. **Single-statement & token checks**: Uses `sqlparse` to enforce exactly one `SELECT` / `WITH ... SELECT` statement and reject DML/DDL, `INTO OUTFILE`, `LOAD_FILE`, `SLEEP`, `BENCHMARK`, and system schema access (`INFORMATION_SCHEMA`, `mysql`, `performance_schema`).
4. **Schema-grounded alias & CTE validation**: Tracks CTE names (`WITH cte AS (...)`) and table aliases (`FROM orders o`) to catch hallucinated tables/columns *before* hitting MySQL without falsely rejecting valid CTEs or `GROUP BY` aliases.
5. **Cost & blast-radius limits**: Blocks `SELECT *`, `CROSS JOIN`, and implicit comma-joins; enforces `LIMIT <= max_rows`; checks `EXPLAIN` row estimates before execution.

### 3. Bounded Self-Healing Repair With Cycle Detection
When a query fails validation, exceeds `EXPLAIN` limits, hits a DB error, or returns `0` rows:
- The engine feeds **structured, actionable diagnostics** back to the LLM (exact violation codes, valid table/column lists, or case-sensitive enum sample values).
- Every candidate query is hashed (`SHA-256` of normalized SQL) to halt oscillation immediately (`cycle_stopped`).

### 4. Citation-Grounded Synthesis & Numeric Verification
- The synthesizer receives only executed query IDs (`Q1`..`Qn`) and bounded result rows.
- `verify_numeric_grounding()` extracts quantitative figures from the generated summary, root cause, and findings and verifies each exists in the executed SQL outputs. Any unverified number is explicitly surfaced in `limitations`.

## Trade-offs & Known Limitations
- `sql_guard.py`'s `ONLY_FULL_GROUP_BY` heuristic intentionally skips CTE outer queries to avoid false positives; MySQL 8.0's strict SQL mode remains the authoritative enforcer at execution time.
- Lexical TF-IDF retrieval works deterministically offline with zero embedding latency, though large enterprise schemas (200+ tables) would benefit from adding dense embeddings (hybrid RRF).
- SQLite's `EXPLAIN QUERY PLAN` does not report exact row estimates like MySQL's `EXPLAIN`, so the SQLite backend approximates scan cost from table row counts.
