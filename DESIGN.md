# System Design & Architecture Rationale

This document answers the five core architectural design questions for the Multi-Agent Content Pipeline Platform.

---

## Q1: Stages Derived from Both Projects' Data & 5-Layer Token Optimization Rationale

### Stage Derivation from Concrete Source Data
Analyzing the two real datasets revealed a clear separation between **source-format ingestion/validation** and **shared content-processing stages** (`config/projects.yaml`):

1. **`telegram` pipeline** (`data/sources/telegram/منبع-۱-کانال-مرجع.json`, `منبع-۲-کانال-مرجع.json`):
   - `ingest` (`ingest_telegram`): Telegram JSON exports represent `text` polymorphically—either a plain `str` or a mixed `list` of strings and entity dicts (e.g., `1001:106` with `{"type": "link", ...}`), plus media-only messages with `text: ""` (`1001:103` photo, `1002:203` sticker). `ingest_telegram` flattens text, extracts `links[]`, resolves effective `reference = forwarded_from or channel_name`, and rejects empty messages (`empty_text`).
   - `validate_source` (`validate_source`): Messages forwarded from unapproved channels (e.g., `1001:104`, `1002:204`) must be blocked using a YAML allowlist (`allowed_references`) after Persian/Arabic character normalization, while trusted forwards (`1001:106` from `مرکز ارزشیابی آموزش و پرورش`) pass.
   - `normalize` (`normalize_text`, `strip_channel_signatures: true`): Unifies `ي`/`ك` → `ی`/`ک`, normalizes ZWNJ/whitespace, and removes trailing channel footers (e.g., `\n\n🆔 @tizhushan_news` on `1002:201`) so identical news from different channels converges before deduplication.
   - `deduplicate` (`deduplicate`, `similarity_threshold: 0.88`): Computes canonical `content_hash` (`sha256` of normalized tokens) and token-set Jaccard similarity against same-project items, catching `telegram:1002:201` as a duplicate of `telegram:1001:102`.
   - `format` (`format_post`, `summarize_threshold: 280`, `max_output_chars: 320`, `include_title: false`): Condenses verbose posts (such as `1001:105`, >500 chars) while passing concise posts straight through and appending extracted source links cleanly.
   - `publish` (`publish`, `human_gate: true`): Parks formatted posts in `waiting_approval` until explicit human approval, then writes `<source_id>-<source_item_id>.txt`.

2. **`websites` pipeline** (`data/sources/websites/yjc_konkur.xml`, `yjc_edu.xml`, `yjc_sci.xml`, `irib_edu.xml`):
   - `ingest` (`ingest_rss`): Parses archived RSS 2.0/Atom XML via stdlib `xml.etree.ElementTree`, extracts deterministic numeric article IDs from `<link>`/`<guid>` (or `sha256` prefix fallback), and rejects malformed/empty entries.
   - `strip_html` (`strip_html`): Web feed descriptions contain HTML markup, `<script>`/`<style>` blocks, and escaped entities (`&nbsp;`, etc.) that Telegram JSON does not have; cleaning them in a dedicated stage keeps `normalize_text` format-agnostic.
   - `normalize` (`normalize_text`, `strip_channel_signatures: false`): Reuses the exact same `normalize_text` implementation with signature stripping disabled by config.
   - `deduplicate` (`deduplicate`, `similarity_threshold: 0.85`): Reuses the shared `deduplicate` agent with a threshold tailored to overlapping news headlines/leads across YJC (`yjc_konkur`, `yjc_edu`, `yjc_sci`) and IRIB (`irib_edu`) feeds—producing real-world cross-feed duplicate detections in `websites` alongside `telegram`.
   - `format` (`format_post`, `summarize_threshold: 280`, `max_output_chars: 360`, `include_title: true`): Reuses `format_post`, configured to prepend the article title and allow 360-char summaries.
   - `publish` (`publish`, `human_gate: true`): Reuses `publish` with the identical human gate.

Every shared stage (`normalize_text`, `deduplicate`, `format_post`, `publish`) has **one implementation** in `src/agents/` and zero project-name conditionals; all differences are YAML stage configs.

### 5-Layer Token Optimization Rationale
Even though `--llm offline` is the default, the pipeline is engineered to minimize LLM token spend when `--llm real` (`GeminiLLMClient`) is enabled:
1. **Filter before LLM:** `ingest_*`, `validate_source`, `strip_html`, and `deduplicate` reject invalid/untrusted items and mark duplicates *before* `format_post` runs—0 tokens spent on noise or duplicates.
2. **Clean before LLM:** `strip_html` and `normalize_text` remove HTML tags, entities, invisible control characters, redundant whitespace, and channel signatures beforehand, minimizing input character/token count.
3. **Minimal payload:** `format_post` passes **only** `clean_text` (`body or title`) to `ctx.llm_client.summarize_for_post()`—never raw JSON/XML, timestamps, IDs, or metadata.
4. **Short-circuit threshold:** `FormatPostAgent.process_item` checks `len(clean_text) > summarize_threshold` (280 chars). Short posts bypass `LLMClient` completely (`used_llm=False`, 0 LLM calls); only long texts invoke summarization, bounded by `max_output_chars` and `maxOutputTokens`.
5. **Idempotent stage progression:** Once an item advances out of `format` (`waiting_approval`, `approved`, or `published`), re-running `run-project` or `run-all` never re-executes `format_post` on it—0 repeat token spend.

---

## Q2: What Was Intentionally NOT Made a Separate Stage and Why

1. **Channel signature stripping (`strip_channel_signatures`) inside `normalize_text`:**
   - Stripping trailing `🆔` / `@handle` / join-footer lines is a tiny deterministic regex pass coupled to whitespace/line cleanup, and it *must* execute immediately before `deduplicate` so `1002:201` hashes identically to `1001:102`. Making it a separate stage would add an extra DB state transition and `runs` row for a config flag (`strip_channel_signatures: true|false`).
2. **Telegram entity/link flattening inside `ingest_telegram`:**
   - Mixed `str` + entity-dict `text` arrays are specific to Telegram export JSON. Flattening them at ingestion time gives all downstream stages a uniform `text`/`links` payload rather than leaking Telegram's raw schema into a separate downstream stage.
3. **Exact hash + Jaccard near-duplicate detection inside one `deduplicate` stage:**
   - Both exact `content_hash` matching and token-set Jaccard similarity operate on the exact same canonical token list (`_canonical_tokens_from_text`) and query the exact same `storage.list_dedup_candidates()` snapshot. Splitting them into two stages would double-tokenize every item and double-query SQLite.
4. **Title prepending & link appending inside `format_post`:**
   - Headline inclusion (`include_title`) and source-link footer deduplication depend directly on the formatted body produced in `format_post` and belong to a single post-composition boundary.
5. **Human approval as a `human_gate: true` stage attribute rather than an agent stage:**
   - Human review is an asynchronous operator action (`approve`), not an automated worker. Modeling it as a stage gate (`waiting_approval` → `approved` via `approvals` table) keeps the `PipelineRunner` loop clean and prevents any worker from bypassing approval.
6. **Dashboard generation (`src/dashboard/generator.py`) as an independent read-only projection rather than a pipeline stage:**
   - Operational visibility must work even on a brand-new empty DB (`cli dashboard`) and never alter pipeline state.

---

## Q3: Error Signature Composition & Bug Ledger Semantics

### Signature Composition
In `BugLedger.make_signature` (`src/platform/bug_ledger.py`) and `PlatformStorage` (`src/platform/storage.py`):
```python
signature = f"{agent_name}:{error_code}"
```
- For deterministic domain rejections (`ItemRejectionError`), `error_code` is the typed code (e.g., `ingest_telegram:empty_text`, `validate_source:untrusted_source`, `strip_html:empty_after_html_strip`).
- For unhandled runtime/transient exceptions that exhaust retries, `error_code = type(exc).__name__` (e.g., `format_post:RuntimeError`).
- **`project` is intentionally excluded** from `bugs.signature`.

### How All Three Bug Ledger Requirements Are Satisfied Simultaneously
1. **Cross-project agent bugs vs. single-project data bugs:**
   - `bugs` is keyed globally by `signature` (`agent_name:error_code`), while each failure inserts an immutable row into `errors` containing `(run_id, bug_signature, project, stage_name, agent_name, item_key, ...)`.
   - `PlatformStorage._hydrate_bug` dynamically computes `projects_affected` via `SELECT DISTINCT project FROM errors WHERE bug_signature = ?`.
   - If the same shared agent fails with the same error across 2+ projects, all occurrences collapse into **one bug** with `len(projects_affected) > 1` (`BugRecord.is_multi_project == True` → `چندپروژه‌ای — اشکال ایجنت`). If it fails in only 1 project, `len(projects_affected) == 1` (`تک‌پروژه‌ای — اشکال داده`).
2. **Auto-reopen on recurrence:**
   - `PlatformStorage._upsert_bug_tx` atomically executes `INSERT INTO bugs ... ON CONFLICT(signature) DO UPDATE SET occurrence_count = bugs.occurrence_count + 1, last_seen_at = excluded.last_seen_at, status = CASE WHEN bugs.status = 'resolved' THEN 'open' ELSE bugs.status END`.
   - Marking a bug `resolved` preserves its history, and any future recurrence automatically flips `status` back to `open`.
3. **Surgical targeted requeue (`bugs requeue <signature>`):**
   - Every rejected item records both `failed_stage` and `failed_bug_signature` on the `items` table (including source-stage rejections via `upsert_ingested_rejection`).
   - `PlatformStorage.requeue_bug(signature)` updates **strictly**:
     ```sql
     UPDATE items
     SET current_stage = failed_stage,
         status = 'pending',
         failed_bug_signature = NULL,
         stage_entered_at = ?,
         updated_at = ?
     WHERE status = 'rejected'
       AND failed_bug_signature = ?
       AND failed_stage IS NOT NULL
     ```
   - On the next run, `PipelineRunner._execute_source_stage` also checks `not (existing.current_stage == stage_cfg.stage and existing.status == ItemStatus.PENDING)` so even source-stage requeued items re-enter cleanly, while healthy items and items rejected under any other signature remain untouched.

---

## Q4: Exact Touchpoints to Add a 3rd Project with a Different Stage Order and 1 New Stage

1. **Stage input data:** Place new source files under `data/sources/<project_3>/...` *(0 code changes)*.
2. **Implement the 1 new agent:** Create `src/agents/<new_agent>.py` subclassing `BaseAgent` (`src/agents/base.py`), defining `name`, `description`, `is_source_agent`, and `process_item` (or `ingest_source`).
3. **Register the new agent:** Add `<NewAgent>()` inside `register_builtin_agents()` in `src/agents/__init__.py`.
4. **Declare the 3rd project:** Add `<project_3>` under `projects:` in `config/projects.yaml` with `display_name`, `output_dir`, `sources`, and its custom-ordered `pipeline` referencing both `<new_agent>` and existing shared agents.

**Zero edits needed anywhere else:**
- `src/config_loader.py` validates the new project and agent dynamically against `AgentRegistry`.
- `src/platform/*` (`app.py`, `runner.py`, `storage.py`, `bug_ledger.py`, `approval_gate.py`) iterates YAML projects and stages generically.
- `src/cli.py` and `src/dashboard/*` (`generator.py`, `template.html`) discover projects, stages, and agents dynamically from config + SQLite.

---

## Q5: Open Design Decisions & Rationale

1. **Offline `DeterministicLLM` default (`--llm offline`) + optional env-only `GeminiLLMClient` (`--llm real`):**
   - Clean-machine evaluation and CI require zero network access and zero paid keys. `DeterministicLLM` splits Persian sentences on `[.؟!؛]\s+` and line breaks, accumulates whole sentences up to `max_chars`, and falls back to word-safe `…` truncation. `GeminiLLMClient` uses stdlib `urllib.request` with `GEMINI_API_KEY` (and optional `GEMINI_MODEL`, default `gemini-2.5-flash`) read strictly from `os.environ`, never stored in code or config.
2. **`summarize_for_post` protocol method naming:**
   - Named `summarize_for_post` (instead of a project-specific name) across `src/llm/base.py`, `deterministic.py`, `gemini.py`, and `src/agents/format_post.py` so `src/llm/` and shared agents remain strictly project-agnostic (verified via zero-match grep for `"telegram"` and `"websites"`).
3. **Minimal pinned `requirements.txt` verified on Python 3.14:**
   - `PyYAML==6.0.2`, `Jinja2==3.1.4`, and `MarkupSafe==3.0.2` are the only third-party packages; `@infra` verified they install and import cleanly on Python 3.14.6 while `.python-version` remains `3.11` as the minimum supported version. All XML parsing, HTTP calls (`scripts/fetch_sources.py`, `GeminiLLMClient`), SQLite persistence, CLI parsing, and unit tests (`unittest`) rely strictly on the Python standard library.
4. **Atomic file writes staged in `data/.tmp/` (`db_path.parent / ".tmp"`):**
   - `PlatformStorage.atomic_write_text` writes temp files inside `db_path.parent / ".tmp"` and moves them with `os.replace` (with `EXDEV` cross-drive fallback and `finally` cleanup), guaranteeing `output/<project>/` never contains `.tmp` or partial files.
5. **SQLite WAL + per-item atomic transactions + defense-in-depth `approvals` ledger:**
   - `PRAGMA journal_mode=WAL`, `foreign_keys=ON`, and `busy_timeout=5000` protect against partial writes and lock errors; each item transition or rejection + error + bug upsert commits atomically. `publish` verifies approval both in `PipelineRunner` (`list_approved_items_for_stage` checking `EXISTS (SELECT 1 FROM approvals ...)`) and inside `PublishAgent` via `ctx.approval_gate.assert_approved(item.item_key)`, while `ApprovalGate.list_approvals` (`ApprovalRecord`) exposes the full approval audit history in CLI (`approvals list`) and dashboard (`#section-approvals`).
6. **Batch `PARTIAL` vs. crash `FAILED` run status semantics:**
   - `PipelineRunner._finalize_batch_status` marks any completed stage batch with `items_failed > 0` as `RunStatus.PARTIAL` (`نیمه‌موفق`) even if `items_succeeded == 0`, reserving `RunStatus.FAILED` (`شکست‌خورده`) strictly for `record_run_crash` when operational retries exhaust and the agent fails to finish.
7. **Strict SQLite-only dashboard project discovery, stuck `approved` monitoring & URL-stripped previews:**
   - `collect_dashboard_data` discovers projects strictly from SQLite tables (`runs`, `items`, `errors`) so an empty DB renders zero ghost projects; optional `config` and `registry` (`BaseAgent.description`, `max_retries`) are used solely to enrich runtime-present projects and build the dynamic `#section-agents` (`کاتالوگ ایجنت‌ها`) and `#section-approvals` (`دفتر تأییدهای انسانی`) views.
   - Stuck-item detection monitors both `pending` (`stage_entered_at`) and `approved` (`updated_at`) items exceeding `stuck_item_minutes`, so approved items left unpublished are surfaced.
   - Waiting-item previews strip `http://`/`https://` URLs before rendering so `dashboard.html` remains 100% free of external URL strings even when website RSS items contain links.
8. **Global CLI flags accepted before or after subcommands:**
   - `src/cli.py` attaches `_build_shared_flags_parser()` (`argument_default=argparse.SUPPRESS`) to both the root parser and every subparser so commands like `run-all --db /tmp/x.db` and `--db /tmp/x.db run-all` behave identically.
9. **Zero-dependency Persian RTL dashboard (`output/dashboard.html`) with progressive enhancement:**
   - All 6 operational sections (plus `#section-agents` and `#section-approvals`) render in plain static HTML (`#F6F5F1` paper canvas, `#FFFFFF` cards, `<code dir="ltr">` strictly for copyable CLI commands and primary IDs) with zero external links or `fetch()` calls, plus a tiny inline `<script>` for Bug Ledger `role="tab"` status filters, project filters, search, and one-click copy buttons.
