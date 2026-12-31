# QueryGuard — 90-Second Demo Video Script

Record your screen in **VS Code** at 1080p (clean dark theme, font size 15–16, hide unrelated notifications).

## Shot List

### 0:00 – 0:15 | Hook & Problem
- **Show**: `README.md` or architecture diagram (`docs/architecture_eval.png`).
- **Say**:
  > "This is **QueryGuard**, a multi-stage LLM root-cause investigation engine for MySQL. Most Text-to-SQL demos just send a prompt to an LLM and run whatever SQL comes back. In production, that breaks on hallucinated columns, destructive SQL, enum casing mismatches, and silent fake numbers. QueryGuard puts deterministic engineering guardrails around every stage."

### 0:15 – 0:35 | Live Investigation With Self-Healing Repair (VS Code Terminal)
- **Run**:
  ```bash
  python -m queryguard.cli investigate "Why did refunds spike in October 2026?"
  ```
- **Highlight on screen**:
  - Schema graph pruned unrelated tables (e.g., `6/10` or `5/10` tables selected with FK join paths).
  - **Q1** attempt #1 was blocked by `SQLGuard` (`UNKNOWN_COLUMN: c.territory`) and automatically repaired on attempt #2.
  - **Q3** attempt #1 returned 0 rows due to lowercase `'west'` and automatically repaired on attempt #2 using case-sensitive enum hints (`'West'`).
  - Final verified root cause pinpointing **SwiftShip + West region + late_delivery/damaged + SKU EL-401**.
  - Numeric grounding score (`100.0%`).

### 0:35 – 0:55 | Adversarial SQL Safety Gate Demo
- **Run**:
  ```bash
  python -m queryguard.cli validate "SELECT order_id FROM orders /*!50000 UNION SELECT password FROM mysql.user */"
  python -m queryguard.cli validate "SELECT * FROM orders LIMIT 10"
  python -m queryguard.cli validate "DELETE FROM orders WHERE order_id = 1"
  ```
- **Say**:
  > "Instead of fragile regex filters, QueryGuard rejects MySQL conditional comments, stacked queries, DoS functions like `SLEEP()`, `SELECT *`, cross joins, and hallucinated columns before anything touches the database."

### 0:55 – 1:15 | Jupyter Notebook & Evaluation Metrics
- **Show**: Open `notebooks/evaluation_and_walkthrough.ipynb` in VS Code Jupyter view.
- **Highlight**: The FK subgraph visualization, `eval_results` table (`100%` adversarial block rate, `0%` false-positive rate), and `docs/incident_refund_spike.png`.

### 1:15 – 1:30 | MySQL Integration & Tests
- **Show**: `docker-compose.yml` + `sql/mysql_readonly_user.sql`, then run `pytest -v`.
- **Say**:
  > "It connects directly to MySQL 8.0 via a least-privilege read-only user with `ONLY_FULL_GROUP_BY` and `MAX_EXECUTION_TIME`, ships with a mirrored SQLite demo DB so anyone can run it in 30 seconds, and passes automated tests. Thanks for watching!"

## Recording Tips
- Use **OBS Studio** or Windows **Snipping Tool (Video mode, Win+Shift+R)** to record cleanly as MP4.
- Upload as an **Unlisted YouTube video** or **Loom link** and paste the link into your README and application.
