# Product Requirements & Production System Design Specification (PRD)

**Project:** Multi-Agent Content Pipeline Platform (`سکوی اجرای پروژه‌های چندایجنتی`)  
**Workspace Root:** `c:\Users\Lenovo\Desktop\Nokhbegan`  
**Quality Bar:** **Production-grade, hiring-evaluation quality — NOT an MVP, prototype, or hackathon script.**  
**Document Purpose:** Complete, unambiguous engineering specification ready for handoff to an implementing AI agent or senior engineer.

---

## 1. Executive Summary & Evaluation Context

This project is a hiring assessment that evaluates **system decomposition, component boundaries, configuration-driven extensibility, fault tolerance, idempotency, observability, and engineering craft**—not mere script writing.

We are building a **single, config-driven, offline-first multi-agent pipeline platform** that:
1. Executes multiple content-production projects with **different stage pipelines** on one shared platform engine.
2. Persists full item state, run telemetry, structured errors, grouped bugs, and human approvals in a single ACID SQLite store.
3. Enforces an **unbypassable human-in-the-loop approval gate** before publishing any content.
4. Groups failures deterministically into an actionable **Bug Ledger** capable of distinguishing cross-project agent defects from single-project data defects, auto-reopening regressions, and performing surgical per-bug requeues.
5. Renders a refined, single-file, zero-dependency, RTL Persian operational console (`output/dashboard.html`) that opens via browser double-click with no server.
6. Verifies all core invariants via a comprehensive stdlib unit/integration test suite **plus** the mandatory 6-check `selftest` CLI command.

Two real projects run on this exact platform:
- **`telegram` project:** Processes the two provided Telegram channel export JSON files already staged in `data/sources/telegram/` (`منبع-۱-کانال-مرجع.json` and `منبع-۲-کانال-مرجع.json`).
- **`websites` project:** Processes locally archived raw RSS/XML snapshots captured once from ≥2 real Iranian education/Konkur news websites (e.g., YJC and IRIB News), executed 100% offline.

**Architecture Boundary:** This is a **Python CLI platform + SQLite + static self-contained HTML console**, NOT a web server and NOT two standalone scripts.

---

## 2. Non-Negotiable Hard Rules & Explicit Engineering Guardrails

Every rule below is a **build-blocking requirement**. Violations invalidate the submission.

### 2.1 The 9 Hard Rules (From Exam Specification)
1. **Two projects on one platform:** Different stage pipelines, **one implementation** per shared stage. Behavioral differences MUST come exclusively from `config/projects.yaml`, NEVER from `if project == "telegram":` branching in platform, shared-agent, or dashboard code.
2. **Stage order is data:** Pipelines are declared in `config/projects.yaml`, never hardcoded in Python.
3. **New project requires zero code changes:** Adding a third project requires only adding a YAML project config entry (plus its input files). Runner, storage, bug ledger, CLI, and dashboard MUST pick it up automatically.
4. **New agent requires zero external code changes:** Adding a new agent requires only implementing the agent and registering it in the agent registry—zero edits to runner, storage, CLI, or dashboard.
5. **Safe re-runs (strict idempotency):** Running any single stage, any project, or the full platform twice in a row MUST NOT create duplicate items, duplicate `.txt` files, duplicate errors for already-rejected items, or regress item progress.
6. **Zero silent errors:** Every item rejection and every run crash MUST be persisted in SQLite, assigned a deterministic bug signature, reflected in run status (`partial` or `failed`), and visible in both `bugs list` and `dashboard.html`.
7. **Unbypassable human approval gate:** Zero code paths, CLI flags, or config shortcuts may publish an unapproved item.
8. **Offline & zero paid keys:** Full end-to-end execution runs locally on a laptop with zero network access and zero paid API keys.
9. **Two-command startup on a clean machine:** One setup command (`python setup_env.py`) + one run command. Zero manual env vars, zero manual config edits, zero undocumented steps.

### 2.2 Explicit Guardrails for Implementing Agents
- **NO secrets anywhere in repo/code/config:** Never hardcode, commit, print, or deliver any API key, token, or `.env` with credentials. The optional real LLM adapter MUST read `GEMINI_API_KEY` (and optional `GEMINI_MODEL`) exclusively from process environment variables **only** when `--llm real` is explicitly passed.
- **NO project-name conditionals:** Before sign-off, grep the entire codebase to prove zero occurrences of `"telegram"` or `"websites"` inside `src/platform/`, `src/dashboard/`, `src/llm/`, or any shared agent (`normalize_text`, `deduplicate`, `format_post`, `publish`).
- **NO silent exception swallowing:** Never write `except Exception: pass` or skip malformed items without recording an error and bug entry.
- **NO log parsing for the dashboard:** `dashboard.html` MUST read strictly from SQLite (`data/platform.db`). Never scrape stdout/stderr or text log files.
- **NO hardcoded project or agent names in dashboard code/template:** Every table/section MUST render dynamically from SQLite + loaded config/registry and render gracefully on a brand-new empty DB.
- **NO faked self-tests:** `selftest` Check #4 (temporary agent) and Check #5 (temporary project) MUST genuinely register a fresh runtime agent and load a fresh temporary YAML project config into the real platform engine, run them end-to-end, regenerate `dashboard.html`, and assert their presence in both SQLite and HTML—with zero code edits outside the test.
- **NO network calls during pipeline runs:** Runtime execution MUST NEVER open network sockets. `scripts/fetch_sources.py` is an isolated one-time snapshot tool that is never imported or called by `src/`.
- **NO stray files in project output folders:** `output/telegram/` and `output/websites/` MUST contain **ONLY** published `.txt` files—no `.gitkeep`, no `.tmp`, no `.json`, no nested subdirectories.
- **NO auto-increment DB counters in output filenames:** Output filenames MUST be derived deterministically from `(source_id, source_item_id)`.
- **NO Windows encoding crashes:** Explicitly configure UTF-8 output (`sys.stdout.reconfigure(encoding="utf-8", errors="replace")` when supported) and pass `encoding="utf-8"` on every single file read/write so Persian text works flawlessly on Windows PowerShell/CMD, Linux, and macOS.

---

## 3. Production Engineering Standards

Because this is a full, production-quality deliverable (not an MVP), enforce these architectural disciplines throughout:

1. **Strict Type Safety & Explicit Domain Models:**
   - Use `from __future__ import annotations`, full type annotations, frozen/strict `@dataclass` models, and `str, Enum` classes for `ItemStatus`, `RunStatus`, `BugStatus`, and `LLMMode`. Never pass untyped dicts across architectural boundaries where a domain model belongs.
2. **Dependency Injection (Zero Global Mutable Singletons):**
   - Encapsulate runtime wiring in a clean `PlatformApp` / `PlatformContext(storage, registry, llm_client, config)`. CLI, `selftest`, and unit tests construct isolated instances against any DB path, config file, or temporary directory with zero cross-test pollution.
3. **ACID Transactions & Crash-Safe Writes:**
   - Configure SQLite with `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;`.
   - Commit each item's processing result (stage advance, duplicate mark, OR rejection + `errors` insert + `bugs` upsert/reopen) inside a single atomic transaction so a mid-batch crash never leaves inconsistent state.
   - Perform atomic file writes for `.txt` outputs and `dashboard.html` (stage temp file in `data/.tmp/` or write via `os.replace` with guaranteed cleanup in `finally`) so no corrupt/partial file is ever left in `output/`.
4. **Fail-Fast Config Schema Validation (`src/config_loader.py`):**
   - Validate `config/projects.yaml` strictly on load: non-empty project list, unique project names, unique stage names per project, every referenced `agent` exists in the registry, valid `output_dir`, valid `sources` declarations, and explicit, clear error messages on misconfiguration.
5. **Clean Separation of Transient Failures vs. Item Rejections:**
   - `ItemRejectionError(error_code, message)` = deterministic item/data/business failure → reject item immediately, record error + bug, continue batch (no useless retries).
   - Unexpected exception (`RuntimeError`, `OSError`, etc.) inside an agent = operational/transient failure → retry up to `agent.max_retries`, track exact `attempts` count on `runs`; if all retries fail, record run-level error + bug, mark run `failed`, and continue running other stages/projects without crashing the platform.
6. **Comprehensive Automated Test Suite (`tests/`):**
   - Build a thorough `unittest` test suite (stdlib—zero extra runtime dependencies!) covering every agent, edge cases, token optimization short-circuiting, retries, crash isolation, idempotency, bug signatures & targeted requeue, human gate enforcement, config validation, and dashboard HTML verification (zero external links, empty-DB safety, dynamic projects/agents).

---

## 4. Tech Stack & Clean-Machine Setup

| Component | Choice | Rationale |
|---|---|---|
| Language | **Python 3.11+** | Cross-platform, modern typing, batteries-included stdlib (`sqlite3`, `xml.etree.ElementTree`, `json`, `html`, `re`, `hashlib`, `argparse`, `unittest`). |
| Storage | **SQLite** (stdlib `sqlite3`) | Single inspectable file (`data/platform.db`), ACID transactions, zero daemon, direct SQL queries for dashboard and bug ledger. |
| Configuration | **YAML** (`PyYAML`) | Readable, clean declarative config for zero-code project onboarding. |
| Templating | **Jinja2** | Clean separation of Persian RTL dashboard template from SQL query logic. |
| One-Time Fetch | stdlib `urllib.request` | Isolated in `scripts/fetch_sources.py`; zero runtime network dependency. |

### Clean-Machine Reproducibility
- `.python-version`: `3.11` (minimum required minor version checked by `setup_env.py`).
- `requirements.txt` (strictly pinned, minimal):
  ```text
  PyYAML==6.0.2
  Jinja2==3.1.4
  MarkupSafe==3.0.2
  ```
- `setup_env.py` (single cross-platform setup command for Windows, Linux, and macOS):
  1. Verifies Python version ≥ version in `.python-version`; exits non-zero with a clear diagnostic if not met.
  2. Creates `.venv/` (if absent) using `venv`.
  3. Installs `requirements.txt` into `.venv/` via `.venv`'s `pip`.
  4. Runs a smoke import check (`yaml`, `jinja2`, `sqlite3`) inside `.venv` and verifies required source files exist.
  5. Prints exact next command to run (`run-all` / `selftest`).

---

## 5. Repository & Output Directory Layout

```text
Nokhbegan/
├── .gitignore
├── .python-version
├── requirements.txt
├── setup_env.py                    # 1-command cross-platform environment setup
├── README.md                       # Copy-pasteable CLI reference & extension guides
├── DESIGN.md                       # Crisp answers to all 5 required exam questions
├── prd.md                          # This specification
├── config/
│   └── projects.yaml               # Declarative project, source, pipeline & gate configs
├── data/
│   ├── platform.db                 # SQLite database (auto-initialized on first run)
│   └── sources/
│       ├── telegram/               # ALREADY STAGED — do not modify source files!
│       │   ├── منبع-۱-کانال-مرجع.json
│       │   └── منبع-۲-کانال-مرجع.json
│       └── websites/
│           ├── yjc_konkur.xml      # Raw RSS captured once via scripts/fetch_sources.py
│           ├── yjc_edu.xml         # Raw RSS captured once (or irib_edu.xml)
│           └── irib_edu.xml        # Raw RSS captured once from iribnews.ir/fa/rss/8/26
├── scripts/
│   └── fetch_sources.py            # Dev-only one-time raw RSS fetcher (NEVER used at runtime)
├── src/
│   ├── __init__.py
│   ├── cli.py                      # Full CLI entrypoint (`python -m src.cli ...`)
│   ├── config_loader.py            # Strict YAML loader + schema validator
│   ├── llm/
│   │   ├── __init__.py
│   │   ├── base.py                 # LLMClient Protocol
│   │   ├── deterministic.py        # Default 100% offline deterministic Persian formatter
│   │   └── gemini.py               # Optional real Gemini API adapter (env-var key only)
│   ├── platform/
│   │   ├── __init__.py
│   │   ├── app.py                  # PlatformApp DI container wiring all components
│   │   ├── models.py               # Strict dataclasses, Enums, ItemRejectionError
│   │   ├── storage.py              # SQLite schema, WAL setup, atomic repository methods
│   │   ├── registry.py             # AgentRegistry (name -> agent instance + max_retries)
│   │   ├── bug_ledger.py           # Signature builder, grouping, auto-reopen, targeted requeue
│   │   ├── approval_gate.py        # Human approval audit ledger + strict gate checks
│   │   └── runner.py               # Orchestrator: retries, run/error logging, stage routing
│   ├── agents/
│   │   ├── __init__.py             # Default built-in agent registration
│   │   ├── base.py                 # BaseAgent contract (pure worker, zero bookkeeping)
│   │   ├── ingest_telegram.py      # Telegram JSON reader (string/array text, empty-text rejection)
│   │   ├── validate_source.py      # Trusted-reference validator (config-driven allowlist)
│   │   ├── ingest_rss.py           # Raw RSS/XML reader (deterministic ID extraction)
│   │   ├── strip_html.py           # HTML tag/script/entity cleaner for web articles
│   │   ├── normalize_text.py       # Shared: Persian/Arabic normalization + optional signature strip
│   │   ├── deduplicate.py          # Shared: exact hash + configurable near-duplicate detection
│   │   ├── format_post.py          # Shared: token-optimized post formatter via LLMClient
│   │   └── publish.py              # Shared: defense-in-depth approval check + UTF-8 .txt writer
│   ├── dashboard/
│   │   ├── __init__.py
│   │   ├── generator.py            # Direct SQLite queries -> self-contained HTML render
│   │   └── template.html           # Editorial RTL Persian Jinja2 template (zero external assets)
│   └── selftest.py                 # Mandatory 6-check self-test runner
├── tests/
│   ├── test_agents.py              # Unit tests for all agents & edge cases
│   ├── test_platform.py            # Idempotency, retries, crash isolation, human gate, config validation
│   ├── test_bug_ledger.py          # Signatures, single vs multi-project scope, reopen, targeted requeue
│   └── test_dashboard.py           # Empty DB, dynamic projects/agents, zero external links check
└── output/
    ├── dashboard.html              # Single-file self-contained Persian dashboard
    ├── telegram/                   # ONLY published .txt files (e.g. 1001-101.txt)
    └── websites/                   # ONLY published .txt files (e.g. yjc_konkur-9123456.txt)
```

---

## 6. Data Sources & Exact Verification Outcomes

### 6.1 Telegram Project (`telegram`) — Already Staged
The two JSON source files are **already present** in `data/sources/telegram/`:
- `data/sources/telegram/منبع-۱-کانال-مرجع.json` (Channel ID `1001`, Name: `کنکور ۱۴۰۵ رسمی`, messages `101–106`)
- `data/sources/telegram/منبع-۲-کانال-مرجع.json` (Channel ID `1002`, Name: `تیزهوشان و نمونه دولتی`, messages `201–204`)

**Fixed Business Rule (configured in YAML, enforced by `validate_source`):**
- Allowed references: `["کنکور ۱۴۰۵ رسمی", "تیزهوشان و نمونه دولتی", "مرکز ارزشیابی آموزش و پرورش"]`.
- Effective reference: `forwarded_from` if present and non-empty; otherwise root channel `name`.
- Messages with empty text or untrusted reference MUST be rejected with recorded item errors (never silently dropped).

**Exact Expected Outcome Matrix (All 10 Messages):**

| `item_key` | Source / Msg | Characteristics | Expected Outcome | Final File (After Approval) |
|---|---|---|---|---|
| `telegram:1001:101` | `1001` / `101` | Plain text, trusted | `waiting_approval` → `published` | `output/telegram/1001-101.txt` |
| `telegram:1001:102` | `1001` / `102` | Plain text, trusted | `waiting_approval` → `published` | `output/telegram/1001-102.txt` |
| `telegram:1001:103` | `1001` / `103` | Photo only, `text: ""` | **Rejected** in `ingest_telegram` (`empty_text`) | None |
| `telegram:1001:104` | `1001` / `104` | Forwarded from `اخبار فوری کنکور` | **Rejected** in `validate_source` (`untrusted_source`) | None |
| `telegram:1001:105` | `1001` / `105` | Very long text (>500 chars), trusted | Condensed in `format_post` → `waiting_approval` → `published` | `output/telegram/1001-105.txt` |
| `telegram:1001:106` | `1001` / `106` | Forwarded from `مرکز ارزشیابی آموزش و پرورش`; `text` is array w/ link | Flattened with link → `waiting_approval` → `published` | `output/telegram/1001-106.txt` |
| `telegram:1002:201` | `1002` / `201` | Exact news of `102` + `\n\n🆔 @tizhushan_news` | Signature stripped → **Duplicate** of `1001:102` in `deduplicate` | None |
| `telegram:1002:202` | `1002` / `202` | Plain text, trusted | `waiting_approval` → `published` | `output/telegram/1002-202.txt` |
| `telegram:1002:203` | `1002` / `203` | Sticker only, `text: ""` | **Rejected** in `ingest_telegram` (`empty_text`) | None |
| `telegram:1002:204` | `1002` / `204` | Forwarded from `اطلاعیه‌های داغ آزمون` | **Rejected** in `validate_source` (`untrusted_source`) | None |

**Exact Verified Telegram Totals:**
- Total items ingested: **`10`**
- Distinct bugs with >1 item: **`2`** (`ingest_telegram:empty_text` = 2 items; `validate_source:untrusted_source` = 2 items)
- Duplicates: **`1`** (`telegram:1002:201`)
- Waiting approval → Published after human approval: **`5`** (`1001-101.txt`, `1001-102.txt`, `1001-105.txt`, `1001-106.txt`, `1002-202.txt`)

### 6.2 Websites Project (`websites`)
- Use `scripts/fetch_sources.py` **once** during build time to fetch raw untouched RSS XML from real Iranian news websites (no VPN needed):
  - `yjc_konkur`: `https://www.yjc.ir/fa/rss/7/168` (باشگاه خبرنگاران جوان — دانشگاه و کنکور)
  - `yjc_edu`: `https://www.yjc.ir/fa/rss/7/158` (باشگاه خبرنگاران جوان — آموزش و پرورش)
  - `irib_edu`: `https://www.iribnews.ir/fa/rss/8/26` (خبرگزاری صدا و سیما — آموزش و پرورش)
  - *(Select ≥2 feeds that fetch cleanly; including both YJC education + konkur or YJC + IRIB maximizes genuine real-world cross-feed duplicates!)*
- Save raw HTTP response bytes untouched to `data/sources/websites/<source_id>.xml`.
- Deterministic `source_item_id`: extract stable numeric article ID from `<link>` / `<guid>` (e.g., `/news/9123456/...` → `9123456`; fallback: first 12 hex chars of `sha256(guid_or_link)`). Output filename: `{source_id}-{source_item_id}.txt`.
- If any RSS entry has empty title and empty description (or malformed fields), reject cleanly with a typed `ItemRejectionError` (e.g., `empty_text` or `missing_item_id`).

### 6.3 Published `.txt` Output Contract
- Path: `output/<project>/<source_id>-<source_item_id>.txt`
- Encoding: **UTF-8** (no BOM).
- Content: **STRICTLY ready-to-publish Persian post text**—if someone copies the entire file and pastes it into a Telegram channel, it must look natural and complete.
  - Forbidden inside `.txt`: raw JSON/XML, internal IDs, timestamps, source metadata headers, debug labels.

---

## 7. Pipeline Design, Agent Contracts & Token Optimization

### 7.1 Declarative Pipelines (`config/projects.yaml`)

```yaml
platform:
  stuck_item_minutes: 60
  stale_run_minutes: 30
  default_max_retries: 2

projects:
  telegram:
    display_name: "پروژه تلگرام"
    output_dir: "output/telegram"
    sources:
      - id: "1001"
        path: "data/sources/telegram/منبع-۱-کانال-مرجع.json"
      - id: "1002"
        path: "data/sources/telegram/منبع-۲-کانال-مرجع.json"
    pipeline:
      - stage: ingest
        agent: ingest_telegram
      - stage: validate_source
        agent: validate_source
        config:
          allowed_references:
            - "کنکور ۱۴۰۵ رسمی"
            - "تیزهوشان و نمونه دولتی"
            - "مرکز ارزشیابی آموزش و پرورش"
      - stage: normalize
        agent: normalize_text
        config:
          strip_channel_signatures: true
      - stage: deduplicate
        agent: deduplicate
        config:
          similarity_threshold: 0.88
      - stage: format
        agent: format_post
        config:
          summarize_threshold: 280
          max_output_chars: 320
          include_title: false
      - stage: publish
        agent: publish
        human_gate: true

  websites:
    display_name: "پروژه سایت‌ها"
    output_dir: "output/websites"
    sources:
      - id: "yjc_konkur"
        path: "data/sources/websites/yjc_konkur.xml"
      - id: "irib_edu"
        path: "data/sources/websites/irib_edu.xml"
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

### 7.2 Agent Specifications (Pure Workers — Zero Bookkeeping)
Every agent implements `BaseAgent` and NEVER touches `runs`, `errors`, `bugs`, or retries:

1. **`ingest_telegram`** *(source agent)*:
   - Parses Telegram JSON export (`id`, `name`, `messages`).
   - Flattens `text` whether it is a plain `str` or a mixed `list` of strings and entity dicts (`{"type": "link", "text": "..."}`), preserving links and extracting `links[]`.
   - Computes effective `reference = msg.get("forwarded_from") or channel_name`.
   - If flattened text is empty/whitespace-only (e.g. photo/sticker `103`, `203`) → yields item record marked with `ItemRejectionError("empty_text", "پیام فاقد متن قابل انتشار است")`.
2. **`validate_source`** *(item agent)*:
   - Reads `allowed_references` from stage config.
   - Normalizes Persian/Arabic characters on both sides before comparing.
   - If `payload["reference"]` is not in `allowed_references` → raises `ItemRejectionError("untrusted_source", f"مرجع نامعتبر: {ref}")`.
3. **`ingest_rss`** *(source agent)*:
   - Parses raw XML (`<rss><channel><item>` or Atom `<entry>`) safely via stdlib `xml.etree.ElementTree`.
   - Extracts deterministic `source_item_id`, `title`, `raw_text` (`description` / `summary`), and `link`.
   - Rejects entries with missing text/title (`empty_text`) or unreadable structure (`malformed_entry`).
4. **`strip_html`** *(item agent)*:
   - Unescapes HTML entities (`html.unescape`), removes `<script>`/`<style>` blocks and HTML tags, collapses leftover entities/control chars into clean text for both `title` and `body`.
   - If body and title become empty after stripping → raises `ItemRejectionError("empty_after_html_strip", ...)`.
5. **`normalize_text`** *(shared item agent)*:
   - Normalizes Arabic `ي`/`ك` → Persian `ی`/`ک`, normalizes Persian/Arabic digits consistently where appropriate for hashing (while keeping readable Persian display text), collapses redundant spaces/newlines, normalizes ZWNJ (`\u200c`).
   - When `strip_channel_signatures: true`: removes trailing Telegram signature lines (e.g., lines containing `🆔`, standalone `@channel_handle` lines, or trailing join-footer lines).
6. **`deduplicate`** *(shared item agent)*:
   - Computes canonical `content_hash = sha256(canonical_tokens)`.
   - Checks existing non-rejected, non-duplicate items in the **same project**:
     1. Exact `content_hash` match (catches `1002:201` vs `1001:102` with 100% precision).
     2. Optional token-set Jaccard similarity ≥ `similarity_threshold` (catches near-identical news stories across Iranian news feeds).
   - If duplicate found → returns `AgentResult(outcome="duplicate", duplicate_of=existing_item_key)` (NOT an error; no bug logged; no output file written).
7. **`format_post`** *(shared item agent — token-optimized)*:
   - Builds clean input using ONLY cleaned text (never raw JSON/XML/metadata).
   - **Token Optimization Short-Circuit:**
     - If `len(clean_text) <= summarize_threshold`: formats directly without calling `LLMClient` (0 LLM tokens!).
     - If `len(clean_text) > summarize_threshold`: calls `llm_client.summarize_for_telegram(clean_text, max_chars=max_output_chars)`.
   - Composes clean final Persian post text (optionally prepending bold-free clean headline when `include_title: true`, and appending official source link cleanly on its own line if present and not already inside text).
8. **`publish`** *(shared item agent — human-gated)*:
   - **Defense-in-depth verification:** Re-queries `approvals` table for `item_key`; raises hard guard error if unapproved (never writes file).
   - Writes UTF-8 `final_text` atomically to `<output_dir>/<source_id>-<source_item_id>.txt`.

### 7.3 Token Optimization Design Summary (Documented in `DESIGN.md` Q1)
1. **Filter before LLM:** Empty posts, untrusted sources, and duplicates are removed before `format_post` → **0 tokens wasted on invalid or duplicate items**.
2. **Clean before LLM:** `strip_html` + `normalize_text` remove HTML tags, entities, extra whitespace, and channel signatures first → minimal input prompt size.
3. **Minimal payload:** Only clean text is sent to `LLMClient`—never raw JSON, dates, IDs, or metadata.
4. **Short-circuit threshold:** Short, already-concise posts bypass the LLM entirely; only long items (e.g. msg `105` or verbose news articles) invoke summarization.
5. **Idempotent stage progression:** Already-formatted items never re-run `format_post` → **0 repeat token spend**.

### 7.4 LLM Interface (`src/llm/`)
```python
class LLMClient(Protocol):
    def summarize_for_telegram(self, text: str, max_chars: int = 320) -> str: ...
```
- **`DeterministicLLM` (default):** Zero network, zero API key, 100% reproducible. Splits Persian sentences cleanly (`[.؟!؛\n]`), accumulates lead sentences up to `max_chars` without cutting mid-word, trims cleanly with `…` if needed, preserves readability.
- **`GeminiLLMClient` (optional):** Activated ONLY via `--llm real`. Reads `GEMINI_API_KEY` and optional `GEMINI_MODEL` (default configurable) exclusively from `os.environ`. Uses a tight Persian system instruction + `maxOutputTokens` cap for token efficiency. Raises a clear configuration error if `--llm real` is passed without `GEMINI_API_KEY`. **Zero keys in code or repo.**

---

## 8. Database Schema & Platform Mechanics

### 8.1 SQLite DDL (`data/platform.db`)

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS items (
    item_key TEXT PRIMARY KEY,               -- "{project}:{source_id}:{source_item_id}"
    project TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_item_id TEXT NOT NULL,
    current_stage TEXT NOT NULL,             -- Current queued stage name, or "done"
    status TEXT NOT NULL,                    -- pending | waiting_approval | approved | published | rejected | duplicate
    payload_json TEXT NOT NULL,              -- JSON working state
    content_hash TEXT,                       -- Canonical dedup hash
    duplicate_of TEXT,                       -- item_key of canonical item if status='duplicate'
    failed_stage TEXT,                       -- Stage where item failed (for targeted requeue)
    failed_bug_signature TEXT,               -- Bug signature linking failed item for requeue
    stage_entered_at TEXT NOT NULL,          -- ISO-8601 UTC timestamp (stuck-item detection)
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    stage_name TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    status TEXT NOT NULL,                    -- running | success | partial | failed
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    attempts INTEGER NOT NULL DEFAULT 1,
    items_processed INTEGER NOT NULL DEFAULT 0,
    items_succeeded INTEGER NOT NULL DEFAULT 0,
    items_failed INTEGER NOT NULL DEFAULT 0,
    error_summary TEXT
);

CREATE TABLE IF NOT EXISTS bugs (
    signature TEXT PRIMARY KEY,              -- "{agent_name}:{error_code}" (project intentionally excluded)
    agent_name TEXT NOT NULL,
    error_code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',     -- open | seen | resolved (human-managed; auto-reopened on recurrence)
    occurrence_count INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    bug_signature TEXT NOT NULL REFERENCES bugs(signature),
    project TEXT NOT NULL,
    stage_name TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    item_key TEXT,                           -- NULL on whole-run crash
    error_code TEXT NOT NULL,
    error_message TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_key TEXT NOT NULL UNIQUE REFERENCES items(item_key),
    approved_at TEXT NOT NULL,
    approved_by TEXT NOT NULL DEFAULT 'human'
);

CREATE INDEX IF NOT EXISTS idx_items_proj_stage_status ON items(project, current_stage, status);
CREATE INDEX IF NOT EXISTS idx_items_proj_hash ON items(project, content_hash);
CREATE INDEX IF NOT EXISTS idx_items_bug_sig ON items(failed_bug_signature);
CREATE INDEX IF NOT EXISTS idx_errors_sig ON errors(bug_signature);
CREATE INDEX IF NOT EXISTS idx_errors_time ON errors(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_proj_agent ON runs(project, agent_name, started_at DESC);
```

### 8.2 Bug Ledger Signature & Requeue Semantics
- **Deterministic single-error signature:** `signature = f"{agent_name}:{error_code}"` (for unhandled exceptions: `error_code = type(exc).__name__`).
- **Distinguishing Agent Bugs vs. Project Data Bugs:**
  - `project` is intentionally excluded from `signature`, so if the same agent breaks with the same `error_code` across 2+ projects, it collapses into **one bug** whose dynamically aggregated `projects_affected` list contains multiple projects (`اشکال مشترک در ایجنت`).
  - If the same agent breaks in only 1 project, `projects_affected` has length 1 (`اشکال داده در یک پروژه`).
- **Auto-Reopen Rule:** When any new error matches a bug currently marked `resolved`, the platform automatically flips `bugs.status` back to `open` and updates `occurrence_count` and `last_seen_at`.
- **Targeted Requeue (`bugs requeue <signature>`):**
  - Selects ONLY `items` where `status = 'rejected' AND failed_bug_signature = <signature>`.
  - Moves each back to `current_stage = failed_stage`, `status = 'pending'`, clears `failed_bug_signature`, refreshes `stage_entered_at`.
  - Never touches rejected items belonging to any other bug.

### 8.3 Strict Human Approval Gate
- When an item finishes the stage immediately preceding a `human_gate: true` stage, the platform moves it to `current_stage = <gated_stage>` with `status = 'waiting_approval'`.
- Executing the gated stage (`publish`) ONLY fetches items where `status = 'approved'` **AND** `EXISTS (SELECT 1 FROM approvals WHERE approvals.item_key = items.item_key)`.
- Unapproved items remain quietly in `waiting_approval` (no error, no file written, visible in dashboard).
- `publish.py` independently re-verifies the `approvals` record before writing any `.txt` file.

---

## 9. Dashboard UI Specification (`output/dashboard.html`) — Anti-AI-Slop Standards

### 9.1 Mandatory Technical Rules
- Single self-contained file at `output/dashboard.html`, opens via double-click (`file://`), zero server.
- **Zero external requests:** No Google Fonts, no CDNs, no external CSS/JS, no `fetch()`, no local sibling JSON loads.
- Persian RTL (`<html lang="fa" dir="rtl">`), dynamic from SQLite (zero hardcoded project/agent names), renders cleanly on an empty DB.

### 9.2 The 6 Mandatory Morning Questions
1. **در حال اجرا (Running Now):** Active runs (`status = 'running'`) with agent, project, stage, and start time.
2. **آخرین اجرای هر ترکیب ایجنت و پروژه (Latest Runs):** Last run per `(project, agent)` with time, duration, items processed/succeeded/failed, attempts, and status pill (`موفق` / `نیمه‌موفق` / `شکست‌خورده`).
3. **وضعیت اقلام هر پروژه (Project Pipeline Breakdown):** Per project, dynamic stage columns showing queued item count per stage + `منتشرشده`, `ردشده`, `تکراری`, and `در انتظار تأیید`.
4. **ده خطای آخر (Last 10 Errors):** Timestamp, project, agent, stage, `<code dir="ltr">item_key</code>`, error code, and message.
5. **موارد گیرکرده و در انتظار (Stuck & Waiting):**
   - Items in `pending` longer than `stuck_item_minutes`,
   - Stale runs stuck in `running` longer than `stale_run_minutes`,
   - Items awaiting human approval (`waiting_approval`), with exact ready-to-copy approval command.
6. **دفتر باگ (Open & Tracked Bugs):** `<code dir="ltr">signature</code>`, agent, affected projects + scope pill (`چندپروژه‌ای — اشکال ایجنت` vs `تک‌پروژه‌ای — اشکال داده`), occurrence count, affected item keys, last seen time, and status (`باز` / `دیده‌شده` / `برطرف‌شده`).

### 9.3 Anti-AI-Slop Visual & UX Craft Standards
Design `dashboard.html` with the calm precision of a **high-craft Swiss/editorial Persian operations console** (think Linear / Stripe Dashboard / Grafana Light — calm, sharp, scannable in under 10 seconds):

- **Color Palette (Strict):**
  - Page canvas: `#F6F5F1` (warm off-white paper)
  - Card surface: `#FFFFFF` with crisp `1px solid #E4E2DA` border, `8px` radius, zero heavy drop shadows
  - Primary text: `#171717`; secondary text: `#57534E`; subtle muted text: `#78716C`
  - Table header surface: `#F1EFE9`; row hover: `#FAF9F6`
  - Semantic pills (high-contrast, restrained saturation):
    - `موفق` / `منتشرشده` / `برطرف‌شده`: `#14532D` on `#DCFCE7`
    - `نیمه‌موفق` / `در انتظار تأیید` / `دیده‌شده`: `#78350F` on `#FEF3C7`
    - `شکست‌خورده` / `ردشده` / `باز`: `#7F1D1D` on `#FEE2E2`
    - `در حال اجرا`: `#1E3A8A` on `#DBEAFE`
    - `تکراری` / neutral: `#374151` on `#F3F4F6`
- **Typography & Bidi Discipline:**
  - Local Persian-friendly stack (zero network fonts): `"Vazirmatn", "IRANSans", "Segoe UI", Tahoma, sans-serif`.
  - Technical identifiers (`signature`, `item_key`, CLI commands, durations) MUST use `<code dir="ltr">` in `ui-monospace, Consolas, monospace` so RTL layout never breaks or reverses hyphens/colons.
  - All numbers use `font-variant-numeric: tabular-nums`.
- **Progressive-Enhancement Zero-Dependency Interactivity (Optional Inline `<script>`):**
  - 100% of data renders in plain static HTML (works even if JS is disabled!).
  - Clean tiny inline `<script>` adds instant **client-side status filter tabs** on the Bug Ledger (`همه` / `باز` / `دیده‌شده` / `برطرف‌شده`) and **one-click copy buttons** for exact CLI commands (`approve <item_key>`, `bugs requeue <signature>`), making the console genuinely useful to an operator without violating any offline/`file://` constraint.
- **Strictly Forbidden AI-Slop Anti-Patterns:**
  - NO dark purple/blue/neon gradients or glowing cards.
  - NO glassmorphism (`backdrop-filter: blur`) or floating 3D effects.
  - NO emoji spam on headings, KPIs, or table headers.
  - NO bloated hero banners or decorative fake charts.

---

## 10. CLI Specification

All commands work identically across Windows (`.venv\Scripts\python`) and Linux/macOS (`.venv/bin/python`). Every mutating/run command can optionally refresh `dashboard.html` or leave explicit `dashboard` generation predictable and documented:

| Operation | Exact Command | Notes |
|---|---|---|
| Setup | `python setup_env.py` | Verifies Python, creates `.venv`, installs pinned deps. |
| Self-Test | `.venv\Scripts\python -m src.cli selftest` | Runs all 6 checks, prints `قبول`/`رد`, exits `0`/`1`. |
| Run 1 Stage | `.venv\Scripts\python -m src.cli run-stage --project <p> --stage <s>` | Runs one stage; prints clear summary including total items in store & rejected count (Phase 1 compliant!). |
| Run 1 Project | `.venv\Scripts\python -m src.cli run-project --project <p>` | Runs all configured stages of `<p>` in order. |
| Run All | `.venv\Scripts\python -m src.cli run-all` | Runs all projects in config order + generates `output/dashboard.html`. |
| Dashboard | `.venv\Scripts\python -m src.cli dashboard` | Generates `output/dashboard.html` directly from SQLite (works on empty DB too). |
| Bugs List | `.venv\Scripts\python -m src.cli bugs list` | Lists all grouped bugs with scope, count, projects, items, last seen, status. |
| Bug Status | `.venv\Scripts\python -m src.cli bugs set-status <signature> <open\|seen\|resolved>` | Human updates bug status. |
| Bug Requeue | `.venv\Scripts\python -m src.cli bugs requeue <signature>` | Returns ONLY failed items of `<signature>` to their `failed_stage`. |
| Human Approve | `.venv\Scripts\python -m src.cli approve <item_key>` *(and `approve --project <p> --all-waiting`)* | Logs approval in `approvals` ledger and unlocks item for `publish`. |
| Unit Tests | `.venv\Scripts\python -m unittest discover -s tests -v` | Runs full production unit & integration test suite. |

*(Global optional flags: `--config <path>`, `--db <path>`, `--output-dir <path>`, `--llm offline|real` defaulting strictly to `offline`.)*

---

## 11. Self-Test Specification (`selftest`)

`python -m src.cli selftest` executes inside a clean temporary directory (isolated DB + temp output folder, using real source files and real platform engine) and prints one line (`قبول` or `رد`) for each of the 6 required invariants, exiting `0` iff all 6 pass:

1. **`اجرای دوباره` (Idempotency):** Run full pipeline twice consecutively; assert item counts per status, error counts, bug counts, and output files are byte-for-byte / count-for-count unchanged.
2. **`دروازه انسانی` (Human Gate):** Run full pipeline including `publish` without approvals → assert 0 `.txt` files and 0 `published` items. Also invoke `publish` directly against an unapproved item → assert refusal and still 0 files.
3. **`خطای بی‌صدا` (No Silent Errors):** Assert every `rejected` item has an exact matching error row in `errors` and is linked to a bug present in `bugs list`.
4. **`ایجنت تازه` (Dynamic New Agent):** Dynamically register a fresh temporary agent at runtime (`temp_selftest_agent`), run it via the platform runner, regenerate `dashboard.html`, and assert it appears in `runs` AND in rendered `dashboard.html` with zero code edits outside the test.
5. **`پروژه تازه` (Dynamic New Project):** Write a temporary YAML project config (`temp_selftest_project`) reusing existing agents in a custom pipeline order, load it into the platform, run it, regenerate `dashboard.html`, and assert it appears in SQLite AND in rendered `dashboard.html` with zero code edits outside the test.
6. **`بدون شبکه` (Zero Network):** Monkey-patch `socket.socket` and `socket.create_connection` to raise `RuntimeError("Network disabled in selftest")`, run the full pipeline + dashboard generation, and assert complete success with zero outbound attempts.

---

## 12. Deliverables & Final Verification Checklist

### Required Deliverables
1. **Clean Git Repository** with all code, `config/projects.yaml`, pinned `requirements.txt`, `.python-version`, `setup_env.py`, saved raw source files (`data/sources/telegram/` & `data/sources/websites/`), `README.md`, and `DESIGN.md`.
2. **Final Run Artifacts (Generated Before Handoff):**
   - `output/telegram/`: all **5** approved Telegram `.txt` files (`1001-101.txt`, `1001-102.txt`, `1001-105.txt`, `1001-106.txt`, `1002-202.txt`) — and NO other files.
   - `output/websites/`: at least **3–5** approved Website `.txt` files — and NO other files.
   - `data/platform.db`: populated with ≥2 distinct bugs (each >1 item) and ≥1 duplicate item.
   - `output/dashboard.html`: regenerated *after* final approvals and publishing.
3. **`README.md`:** Copy-pasteable commands for every row in Section 10 (both Windows & Unix/macOS syntax) + exact, tested step-by-step instructions for adding a **new source**, a **new project**, and a **new agent**.
4. **`DESIGN.md`:** Concise, sharp engineering answers to all 5 required questions (Page 6):
   - Q1: Stages derived from both projects' data and why (including token optimization rationale).
   - Q2: What was intentionally NOT made a separate stage and why.
   - Q3: Error signature composition and how both Bug Ledger requirements are simultaneously satisfied.
   - Q4: Exact touchpoints if a 3rd project with a different stage order and 1 new stage is added.
   - Q5: Open design decisions taken and rationale (plus any deliberate enhancements/deviations).
5. **Silent Demo Video (≤5 minutes, no audio):** Recording sequence:
   1. Run `python setup_env.py` + `run-all`
   2. Double-click `output/dashboard.html` in browser and scroll through all 6 sections
   3. Run `run-all` again and verify unchanged counts in terminal & refreshed dashboard
   4. Approve a waiting item (`approve <item_key>`), run `publish`, open its generated `.txt` file
   5. Run `bugs list`, mark a bug status, and run `bugs requeue <signature>`
   6. Run `selftest` and show all 6 checks printing `قبول`

### Final Pre-Handoff Verification Gate (Implementing Agent MUST Pass All 8)
- [ ] `python setup_env.py` succeeds cleanly with exit code `0`.
- [ ] `.venv\Scripts\python -m unittest discover -s tests -v` — 100% tests pass.
- [ ] `.venv\Scripts\python -m src.cli selftest` — all 6 checks print `قبول`, exit code `0`.
- [ ] `output/telegram/` has strictly 5 UTF-8 `.txt` files (and zero extra files); `output/websites/` has ≥3 clean UTF-8 `.txt` files (and zero extra files).
- [ ] `output/dashboard.html` contains zero `http://`, `https://`, `<link`, or `fetch(` external asset references, and opens cleanly via `file://`.
- [ ] Generating `dashboard.html` against an empty temp SQLite DB succeeds with zero errors.
- [ ] Repo grep confirms **zero** hardcoded API keys/secrets and **zero** `if project ==` checks in `src/platform/`, `src/dashboard/`, `src/llm/`, or shared agents.
- [ ] `README.md` instructions for adding a source/project/agent are verified accurate against the actual implementation.
