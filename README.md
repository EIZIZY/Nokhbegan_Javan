# Multi-Agent Content Pipeline Platform (`سکوی اجرای پروژه‌های چندایجنتی`)

A config-driven, offline-first multi-agent content pipeline platform built with Python, SQLite, and a self-contained Persian RTL operational console (`output/dashboard.html`).

- **Single shared engine, multiple pipelines:** `telegram` and `websites` run on the same `PipelineRunner`, `PlatformStorage`, `BugLedger`, `ApprovalGate`, and CLI—configured declaratively in [`config/projects.yaml`](config/projects.yaml).
- **Strict idempotency & zero silent errors:** Re-running stages or projects never duplicates items or output files; every rejection and runtime crash is persisted in SQLite (`data/platform.db`) and grouped in the Bug Ledger.
- **Unbypassable human approval gate:** Nothing is written to `output/<project>/` until explicitly approved via `approve`.
- **100% offline by default:** Uses `DeterministicLLM` (`--llm offline`) with zero network calls and zero API keys required.

---

## Quickstart (2-Command Clean-Machine Setup & Run)

Requires **Python 3.11+** (tested on Python 3.11+ through 3.14.6; see [`.python-version`](.python-version)).

### Windows (PowerShell)

```powershell
python setup_env.py
.venv\Scripts\python -m src.cli run-all
```

### Linux / macOS

```bash
python3 setup_env.py
.venv/bin/python -m src.cli run-all
```

What those two commands do:
1. `setup_env.py` verifies Python ≥ 3.11, creates `.venv/`, installs pinned dependencies from [`requirements.txt`](requirements.txt) (`PyYAML==6.0.2`, `Jinja2==3.1.4`, `MarkupSafe==3.0.2`), verifies `yaml` / `jinja2` / `sqlite3` imports, and checks that all configured source files exist.
2. `run-all` initializes `data/platform.db`, executes every stage of `telegram` and `websites` in YAML order, parks valid items at `publish` in `waiting_approval` (writing **0** `.txt` files until human approval), and generates [`output/dashboard.html`](output/dashboard.html).

Open `output/dashboard.html` directly in any browser (`file://`)—no web server required.

To approve waiting items and publish `.txt` files:

```powershell
# Windows PowerShell
.venv\Scripts\python -m src.cli approve --project telegram --all-waiting
.venv\Scripts\python -m src.cli run-stage --project telegram --stage publish
.venv\Scripts\python -m src.cli dashboard
```

```bash
# Linux / macOS
.venv/bin/python -m src.cli approve --project telegram --all-waiting
.venv/bin/python -m src.cli run-stage --project telegram --stage publish
.venv/bin/python -m src.cli dashboard
```

---

## Global CLI Flags

All global flags are optional and accepted **either before or after** the subcommand:

| Flag | Default | Description |
|---|---|---|
| `--config <path>` | `config/projects.yaml` | Path to declarative YAML configuration file. |
| `--db <path>` | `data/platform.db` | Path to SQLite database file (auto-initialized on first run). |
| `--output-dir <path>` | Config `output_dir` / `output/dashboard.html` | Override base output root. Project outputs write to `<output-dir>/<project>/` and the dashboard writes to `<output-dir>/dashboard.html`. |
| `--llm offline\|real` | `offline` | `offline` uses `DeterministicLLM` (zero network/keys). `real` uses `GeminiLLMClient` and requires `GEMINI_API_KEY` (plus optional `GEMINI_MODEL`, default `gemini-2.5-flash`) in environment variables. |

---

## Complete CLI Reference

Every command below works identically on Windows PowerShell and Linux/macOS.

### 1. Setup

- **Windows PowerShell:**
  ```powershell
  python setup_env.py
  ```
- **Linux / macOS:**
  ```bash
  python3 setup_env.py
  ```

### 2. Self-Test (`selftest` — 6 Isolated Invariant Checks)

Runs all 6 mandatory invariants (`اجرای دوباره`, `دروازه انسانی`, `خطای بی‌صدا`, `ایجنت تازه`, `پروژه تازه`, `بدون شبکه`) inside an isolated temporary directory, prints `قبول` or `رد` per check, and exits `0` only if all 6 pass.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli selftest
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli selftest
  ```

### 3. Run 1 Stage (`run-stage`)

Runs a single configured stage and prints processed/succeeded/duplicated/failed counts plus total and rejected items in store.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli run-stage --project <p> --stage <s>
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli run-stage --project <p> --stage <s>
  ```
- **Example:**
  ```powershell
  .venv\Scripts\python -m src.cli run-stage --project telegram --stage ingest
  ```

### 4. Run 1 Project (`run-project`)

Runs all configured stages of `<p>` sequentially in YAML order.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli run-project --project <p>
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli run-project --project <p>
  ```
- **Example:**
  ```powershell
  .venv\Scripts\python -m src.cli run-project --project websites
  ```

### 5. Run All (`run-all`)

Runs all projects declared in `config/projects.yaml` in order and regenerates `output/dashboard.html`.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli run-all
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli run-all
  ```

### 6. Dashboard (`dashboard`)

Generates `output/dashboard.html` directly from SQLite (also works cleanly on a brand-new or non-existent DB).

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli dashboard
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli dashboard
  ```

### 7. Bugs List (`bugs list`)

Lists all grouped bugs (`<agent_name>:<error_code>`) with status, occurrence count, scope (`چندپروژه‌ای — اشکال ایجنت` vs `تک‌پروژه‌ای — اشکال داده`), affected projects, affected item keys, and last seen timestamp.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli bugs list
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli bugs list
  ```

### 8. Bug Status (`bugs set-status`)

Updates a bug's triage status (`open`, `seen`, or `resolved`). Note: if a `resolved` bug recurs, the platform automatically reopens it to `open`.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli bugs set-status <signature> <open|seen|resolved>
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli bugs set-status <signature> <open|seen|resolved>
  ```
- **Example:**
  ```powershell
  .venv\Scripts\python -m src.cli bugs set-status validate_source:untrusted_source seen
  ```

### 9. Bug Requeue (`bugs requeue`)

Surgically returns **only** `rejected` items whose `failed_bug_signature` matches `<signature>` back to `current_stage = failed_stage` and `status = pending` (including source-stage rejections). Never touches healthy items or items belonging to any other bug.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli bugs requeue <signature>
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli bugs requeue <signature>
  ```
- **Example:**
  ```powershell
  .venv\Scripts\python -m src.cli bugs requeue validate_source:untrusted_source
  ```

### 10. Human Approve (`approve`)

Records approval in the `approvals` audit table and moves waiting items from `waiting_approval` to `approved`, unlocking them for the `publish` stage. After approving, the CLI prints a `Next step:` reminder to run `run-stage --project <p> --stage publish` to write the `.txt` file(s).

- **Single item — Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli approve <item_key>
  ```
- **Single item — Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli approve <item_key>
  ```
- **All waiting items for a project — Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli approve --project <p> --all-waiting
  ```
- **All waiting items for a project — Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli approve --project <p> --all-waiting
  ```
- *(Omit `--project <p>` with `--all-waiting` to approve waiting items across all projects.)*

### 11. Agents List (`agents list`)

Lists all registered pipeline agents with their type (`source` or `item`), retry override (`default` or integer), and Persian `description`.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli agents list
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli agents list
  ```

### 12. Approvals Audit Ledger (`approvals list`)

Lists recorded human approvals (`item_key`, `project`, `current_stage`, `item_status`, `approved_by`, `approved_at`), optionally filtered by `--project`.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m src.cli approvals list
  .venv\Scripts\python -m src.cli approvals list --project telegram
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m src.cli approvals list
  .venv/bin/python -m src.cli approvals list --project telegram
  ```

### 13. Unit & Integration Test Suite

Runs the full stdlib `unittest` suite across `tests/`.

- **Windows PowerShell:**
  ```powershell
  .venv\Scripts\python -m unittest discover -s tests -v
  ```
- **Linux / macOS:**
  ```bash
  .venv/bin/python -m unittest discover -s tests -v
  ```

---

## Extension Guides

### (a) Adding a New Source to an Existing Project

Zero code changes required—only stage the source file and declare it in [`config/projects.yaml`](config/projects.yaml).

1. **Stage the source file** in the format expected by the project's ingest agent:
   - For `websites` (`ingest_rss`): place an RSS 2.0 or Atom XML snapshot under `data/sources/websites/`, e.g. `data/sources/websites/isna_edu.xml`.
   - For `telegram` (`ingest_telegram`): place a Telegram JSON export (`{"id": ..., "name": "...", "messages": [...]}`) under `data/sources/telegram/`, e.g. `data/sources/telegram/source-3.json`.
2. **Register the source in [`config/projects.yaml`](config/projects.yaml)** under `projects.<project>.sources` with a unique `id` (used in output filenames `<source_id>-<source_item_id>.txt`):
   ```yaml
   projects:
     websites:
       sources:
         - id: "yjc_konkur"
           path: "data/sources/websites/yjc_konkur.xml"
         - id: "yjc_edu"
           path: "data/sources/websites/yjc_edu.xml"
         - id: "yjc_sci"
           path: "data/sources/websites/yjc_sci.xml"
         - id: "irib_edu"
           path: "data/sources/websites/irib_edu.xml"
         - id: "isna_edu"
           path: "data/sources/websites/isna_edu.xml"
   ```
   *(If adding a source to `telegram`, also add any new trusted channel/forward names to `validate_source`'s `config.allowed_references` list if they should pass validation.)*
3. **Verify and run:**
   ```powershell
   python setup_env.py
   .venv\Scripts\python -m src.cli run-project --project websites
   ```
   Existing items from earlier sources are skipped idempotently; only items from the new source are ingested and processed.

---

### (b) Adding a New Project (Zero Code Changes)

The runner, SQLite storage, bug ledger, CLI, and `output/dashboard.html` discover projects dynamically from YAML. **No Python files need to be modified.**

1. **Prepare input data** under `data/sources/<new_project>/` (e.g., `data/sources/news_portal/feed.xml`).
2. **Add the project entry to [`config/projects.yaml`](config/projects.yaml)** under `projects:`:
   ```yaml
   projects:
     news_portal:
       display_name: "پروژه پورتال خبری"
       output_dir: "output/news_portal"
       sources:
         - id: "portal_main"
           path: "data/sources/news_portal/feed.xml"
       pipeline:
         - stage: ingest
           agent: ingest_rss
         - stage: strip_html
           agent: strip_html
         - stage: normalize
           agent: normalize_text
           config:
             strip_channel_signatures: false
         - stage: deduplicate
           agent: deduplicate
           config:
             similarity_threshold: 0.85
         - stage: format
           agent: format_post
           config:
             summarize_threshold: 280
             max_output_chars: 360
             include_title: true
         - stage: publish
           agent: publish
           human_gate: true
   ```
   Validation enforced automatically by [`src/config_loader.py`](src/config_loader.py):
   - Project key must be unique and non-empty.
   - `sources` must be non-empty with unique `id` values.
   - `pipeline` must be non-empty with unique `stage` names, and every `agent` must exist in the registry.
3. **Run the new project:**
   ```powershell
   .venv\Scripts\python -m src.cli run-project --project news_portal
   .venv\Scripts\python -m src.cli dashboard
   ```
   The new project immediately appears in `output/dashboard.html`, `bugs list`, and `approve --project news_portal --all-waiting`.

---

### (c) Adding a New Agent (Zero External Code Changes Outside `src/agents/`)

Adding a new agent requires changes **only inside `src/agents/`**—zero edits to `src/platform/`, `src/config_loader.py`, `src/cli.py`, or `src/dashboard/`.

1. **Implement the agent module** in `src/agents/<my_agent>.py` by subclassing `BaseAgent` ([`src/agents/base.py`](src/agents/base.py)):
   - Keep the agent a **pure worker**: never touch `runs`, `errors`, `bugs`, or retry loops directly.
   - Raise `ItemRejectionError(error_code, message)` for deterministic item/data rejections; let unexpected operational exceptions propagate so `PipelineRunner` handles retries and run logging.
   - Example item-processing agent:
     ```python
     from __future__ import annotations

     from src.agents.base import BaseAgent
     from src.platform.models import AgentContext, AgentResult, ItemRecord, ItemRejectionError


     class AddHashtagsAgent(BaseAgent):
         """Appends configured Persian hashtags to formatted posts."""

         name = "add_hashtags"
         description = "افزودن هشتگ‌های پیکربندی‌شده به انتهای متن پست"
         is_source_agent = False
         # Optional per-agent retry override (None falls back to platform.default_max_retries):
         max_retries = None

         def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
             tags = ctx.stage_config.get("tags", [])
             text = str(item.payload.get("final_text") or item.payload.get("text") or "").strip()
             if not text:
                 raise ItemRejectionError("empty_text", "متن برای افزودن هشتگ خالی است")
             if tags:
                 hashtag_line = " ".join(f"#{t.lstrip('#')}" for t in tags)
                 text = f"{text}\n\n{hashtag_line}"
             return AgentResult(outcome="ok", payload={"final_text": text})
     ```
   - *(If building a source ingestion agent instead, set `is_source_agent = True` and implement `ingest_source(self, source: SourceConfig, ctx: AgentContext) -> list[SourceItemDraft]`.)*
2. **Register the agent** in [`src/agents/__init__.py`](src/agents/__init__.py) inside `register_builtin_agents`:
   ```python
   from src.agents.add_hashtags import AddHashtagsAgent
   ...
   def register_builtin_agents(registry: AgentRegistry) -> AgentRegistry:
       for agent in (
           IngestTelegramAgent(),
           ValidateSourceAgent(),
           IngestRSSAgent(),
           StripHTMLAgent(),
           NormalizeTextAgent(),
           DeduplicateAgent(),
           FormatPostAgent(),
           PublishAgent(),
           AddHashtagsAgent(),
       ):
           registry.register(agent)
       return registry
   ```
3. **Use it in [`config/projects.yaml`](config/projects.yaml)** on any project stage:
   ```yaml
   - stage: add_hashtags
     agent: add_hashtags
     config:
       tags: ["کنکور", "آموزش"]
   ```
   Run `.venv\Scripts\python -m src.cli run-stage --project <p> --stage add_hashtags` (or `run-project` / `run-all`). Both `PipelineRunner` and the dashboard pick up the new agent automatically.

---

## Project Layout

- [`config/projects.yaml`](config/projects.yaml) — Declarative project sources, pipelines, and gate configuration.
- [`data/sources/telegram/`](data/sources/telegram/) — Staged Telegram JSON exports (`منبع-۱-کانال-مرجع.json`, `منبع-۲-کانال-مرجع.json`).
- [`data/sources/websites/`](data/sources/websites/) — Locally archived RSS/XML snapshots (`yjc_konkur.xml`, `yjc_edu.xml`, `yjc_sci.xml`, `irib_edu.xml`).
- [`scripts/fetch_sources.py`](scripts/fetch_sources.py) — Dev-only one-time RSS snapshot fetcher (never imported at runtime).
- [`src/platform/`](src/platform/) — Core engine (`app.py`, `runner.py`, `storage.py`, `registry.py`, `bug_ledger.py`, `approval_gate.py`, `models.py`).
- [`src/agents/`](src/agents/) — Pure worker agents and `register_builtin_agents`.
- [`src/llm/`](src/llm/) — `LLMClient` protocol, `DeterministicLLM` (default), and optional `GeminiLLMClient`.
- [`src/dashboard/`](src/dashboard/) — Self-contained Persian RTL HTML dashboard generator and template.
- [`src/cli.py`](src/cli.py) & [`src/selftest.py`](src/selftest.py) — CLI entrypoint and 6-check isolated self-test suite.
- [`tests/`](tests/) — Stdlib `unittest` suite.
