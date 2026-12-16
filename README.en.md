# Obsidian Agent Memory

[![License: MIT](https://img.shields.io/badge/License-MIT-5D5FD6?style=flat-square)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square)](https://www.python.org/)
[![Zero dependencies](https://img.shields.io/badge/dependencies-zero-success?style=flat-square)](#six-design-principles)
[![Obsidian](https://img.shields.io/badge/Obsidian-vault-7C3AED?style=flat-square)](https://obsidian.md/)
[![MCP](https://img.shields.io/badge/MCP-ready-0E7A6B?style=flat-square)](#quick-start)

**[English](README.en.md) · [中文](README.md)**

> Turn an ordinary Obsidian vault into **long-term memory shared by humans and AI agents**.

Markdown files are the single source of truth. A dependency-free Python engine exposes five primitives — `recall`, `overview`, `remember`, `link`, `distill` — through three entry points: **CLI**, **MCP**, and **session hooks**.

**No daemon, no API key, no third-party dependencies** — your memory stays a plain note you can read, edit, back up and migrate.

Every trade-off is recorded in [DESIGN.md](DESIGN.md). The methodology draws on eight projects — ReMe, TencentDB Agent Memory, mnemon, Graphiti, Letta, A-MEM, OpenViking and Mem0 (see [Standing on the shoulders of giants](#standing-on-the-shoulders-of-giants)) — but the implementation is independent: roughly 1,900 lines of Python.

## Why

Agents forget everything between sessions. Existing approaches fall into roughly four patterns (a full comparison lives in [DESIGN.md](DESIGN.md#9-与七家的完整对照)):

| Pattern | Examples | Where memory lives | Who curates it |
|---|---|---|---|
| LLM-embedded | Mem0, Letta | a database | the LLM |
| File injection | Claude Code-style | prompt fragments | nobody |
| MCP tools | claude-mem | inside the tool | the tool itself |
| LLM-supervised engine | mnemon | SQLite | LLM + code |

This project takes a different position:

> **The discipline of file injection plus the automation of an engine — but the files always stay in Obsidian.**
> Memory is not "a hidden row in a database" and not "a prompt fragment only the LLM can see". First and foremost, it is a note you own.

## Six design principles

1. **Files are the source of truth; software is derived.** The index (`Index.md`), the graph and the dedup ledger can all be rebuilt at any time. Delete any cache under `meta/` and nothing is lost.
2. **The model proposes, the program adjudicates, the human sets the boundary.** The LLM decides *what* to remember and *how* to relate things; deduplication, graph traversal, invalidation and index rebuilds are deterministic code; you can correct anything from Obsidian.
3. **Append, never overwrite. Invalidate, never delete.** Correcting an old memory means appending an update plus a date. When a new statement supersedes an old one, the old note is marked `status: superseded` and its original text is preserved (Graphiti-style).
4. **Zero infrastructure.** Python standard library (≥3.9) and ripgrep. No database, no vector store, no API key.
5. **Fail open.** Any problem inside a hook silently passes through. Memory is an assistant — it must never block the message stream.
6. **Token economy.** Reuse available summaries; retrieve and read progressively only when information is missing. By default, only resident preferences are injected at session start; the agent calls MCP retrieval when the current context has a gap.

## Architecture

<img src="docs/architecture.en.svg" alt="Architecture overview: human (read/write in Obsidian) plus git backup → Markdown memory vault (Entities, Patterns, Mistakes, Decisions, Sessions and Index.md) → deterministic engine meta/memory_engine.py (recall, remember, link, distill) → three entry points: CLI, MCP and session hooks" width="100%">

> The Chinese-language diagram lives in [docs/architecture.svg](docs/architecture.svg).

## Memory taxonomy (CoALA categories × TAM distillation pipeline)

| Folder | Memory type | What goes in | Matching TAM layer |
|---|---|---|---|
| `Sessions/` | Episodic | dated events, snapshots, raw evidence | L0 raw conversation |
| `Entities/` | Semantic | stable facts about people, projects, tools, references — what they *are* | L1 atomic facts + L2 scenes |
| `Patterns/`, `Mistakes/` | Procedural | reusable practices, collaboration preferences, pitfalls | L2 procedural knowledge |
| `Decisions/` | Decision records | problem → options → choice → rationale (ADR style) | L2 consolidated |
| resident set / user profile | Persona | preferences that hold across projects, injected at session start | L3 persona |

`distill` deterministically surfaces the Sessions that no upper-layer memory references yet — that is, the ones still un-distilled L0. Distillation writes an upper-layer note with `remember --link "<session-slug>:entity:distilled from this record"`: **the provenance edge *is* the completion marker**, mirroring TAM's white-box provenance, but built into the data structure rather than a side log.

## The five primitives

| Primitive | What it does | Who decides |
|---|---|---|
| `recall "question"` | Scores by lexical match (rarity-weighted), expands two hops along typed edges, fuses with RRF and applies gentle `[0.94, 1.06]` tie-breaking from a three-factor lifecycle vitality score. Every hit carries its evidence, matched terms, arrival path and vitality; supports `--folder / --tag / --since / --until / --source` filters, `--include-expired`, `--max-chars` output budgeting, and `--trace` white-box retrieval trajectory; invalidated/expired notes are downweighted or hidden by default. | Code scores, the agent decides what to use |
| `overview [folder\|slug]` | Deterministically builds an L1 directory semantic-container overview (counts, invalidated count, top tags, hub nodes, recent notes) or a single-note L1 structural outline; paired with `read --level L0\|L1\|L2` and `--max-chars` for progressive loading with zero LLM cost and zero sidecar drift. | Code summarizes structure, agent drills into L2 on demand |
| `remember --title --folder --desc --text` | Skips identical sentences only; different sentences with ≥30% 4-gram overlap are conflict candidates, preserving changes to negation, numbers, versions and command flags. Supports expiration and relative-time guards; appends or creates notes, refreshes description/update date, rebuilds the index and returns neighbour hints. | The LLM writes the content, code dedups and persists it |
| `link A B <type> "why"` | Records a typed edge (entity / causal / temporal / semantic / supersedes); `supersedes` propagates an invalidation marker onto the older note. | The LLM judges the relation, code writes it |
| `distill` | Lists the Sessions that are still raw evidence awaiting distillation. | Code detects, the LLM or a human distils |
| `doctor` | Deterministic vault health check: scans broken `[[wikilink]]`s, expired/superseded notes, missing frontmatter, orphan notes, low-vitality candidates (`Sessions`/`Entities` with vitality `< 0.30`), and pending distill count. | Code checks, human or agent cleans up |

```bash
$ python3 meta/memory_cli.py remember --title sample-tool-preference --folder Patterns \
    --desc "Common rg invocations"\
    --text "rg respects .gitignore by default; add an explicit --hidden flag when dot-directories matter."
[receipt] created → …/Patterns/sample-tool-preference.md
wrote 1 new entry: …
neighbour hints (may deserve an edge — judge for yourself):
  - [[sample-cli-toolkit]] — …
index: rebuilt
```

## Session hooks (mnemon's lifecycle, reordered by token cost)

| Stage | Event | What happens |
|---|---|---|
| **Prime** | `SessionStart` | Injects the vault location, on-demand loading policy, command usage and the resident preference list (`meta/resident-memory.md` — the file *is* the source of truth, so curating the resident set means editing that file) |
| **Remind (optional)** | `UserPromptSubmit` | Legacy `remind` can inject up to four direct matches plus two typed-relation summaries; it is not registered by default |
| **Nudge (optional)** | Merged into legacy Remind | Can add write-back reminders for explicit preferences, conventions or decisions; by default the agent decides when to persist them |

Any exception is silently swallowed. The optional legacy `remind` command still deduplicates injected note revisions within a session, reinjects updated notes, suppresses nudges for long pasted/scheduled prompts (>600 chars), and logs locally; these behaviors do not require a per-prompt hook to be registered.

### On-demand loading and token cost

Handle ordinary questions and self-contained tasks directly. When user preferences, project history, past decisions or known pitfalls matter, use memory in this order:

1. Reuse relevant injected summaries or content already read in this session; do not repeat `recall` when they are sufficient.
2. Retrieve only when information is missing. Prefer a scoped `folder`, a small result count and a `max_chars` output budget.
3. Read the `L1` outline and key points first, then the relevant `L2` lines when details are needed.
4. Read the full `Index.md` only for a vault-wide overview or index maintenance, rather than at every session start.

This policy reduces extra agent tool calls and context reads. The per-prompt `remind` hook is disabled by default, so continuous conversations reuse their current context; the agent calls `memory_recall` only when information is missing. Running `memory_hook.py remind` manually remains available for protocol tests or explicit integrations. Retrieval, deduplication and graph traversal do not call an LLM themselves; summaries, note bodies and tool descriptions still occupy input tokens when included in model context, and tool round trips add latency. `max_chars` is a character budget, not a token count. Measure engine latency separately from token savings across complete tasks.

Startup guidance prefers MCP and includes one complete CLI fallback command; use subcommand `--help` for other operations. Recall injections refer back to that entry point instead of repeating the full command. Regression tests print progress and a summary by default, retaining full failure diagnostics; add `-v` for individual test names.

## Standing on the shoulders of giants

| Source | What we took | How we localized it |
|---|---|---|
| [ReMe](https://github.com/agentscope-ai/ReMe) | "Files are memory", the index is derived, the no-SKIP review discipline | ReMe needs its own service and workspace layout; here the vault *is* the Obsidian library |
| [mnemon](https://github.com/mnemon-dev/mnemon) | The LLM-supervised / code-adjudicated split, three primitives, the Prime/Remind/Nudge lifecycle | Memory stays in Markdown instead of SQLite; Nudge moved from post-answer to prompt time |
| [TencentDB Agent Memory](https://github.com/TencentCloud/TencentDB-Agent-Memory) | L0→L3 layered distillation, white-box provenance | A resident LLM pipeline → deterministic `distill` detection plus batched review distillation; provenance becomes a provenance edge |
| [Graphiti](https://github.com/getzep/graphiti) | The "invalidate, don't delete" bi-temporal idea | The minimal subset only: `supersedes` propagation and downweighted recall with a replacement label; no point-in-time queries |
| [Letta](https://github.com/letta-ai/letta) | Core memory blocks (a data-driven resident set), background curation | The resident list is one Markdown file; background curation becomes a scheduled review task |
| [A-MEM](https://arxiv.org/abs/2502.12102) | New memories trigger neighbourhood reorganization | `remember` receipts carry neighbour hints; whether to actually create an edge is still up to the LLM or you |
| [OpenViking](https://github.com/volcengine/OpenViking) | L0/L1/L2 progressive context loading, directory semantic containers, path-scoped retrieval and observable retrieval trajectories | Dropped the daemon server and async LLM sidecar queue (avoiding dedup fragmentation and lag); implemented deterministic on-demand `read --level L0\|L1\|L2`, `overview`, and `recall --folder/--trace` with zero drift |
| [Mem0](https://github.com/mem0ai/mem0) | `expiration_date` soft expiration, write-time conflict resolution (`ADD/UPDATE/NOOP`) and metadata/date-range filters | Dropped the vector/graph DBs and background LLM auto-extraction (avoiding junk facts); implemented `expires` frontmatter soft-hiding, `possible_conflicts` hints for different sentences with ≥30% overlap in `remember`, and `recall --tag/--since/--until/--source` |
| AWS AgentCore Memory (2026-09) | Three-factor lifecycle vitality scoring (creation recency + last-access recency + access frequency) | Access counts live in a zero-intrusion sidecar ledger (`.memory-runtime/access_ledger.json`, never touching Markdown or git); 45-day (`Sessions`) / 180-day (`Entities`) half-lives with `Patterns`/`Mistakes`/`Decisions` exempt; gentle `[0.94, 1.06]` tie-breaking in `recall` and `< 0.30` candidates surfaced in `doctor` without auto-deletion |

## Quick start

### Obsidian observability dashboard

Counters distinguish retrieval requests, returned notes, L0/L1/L2 engine reads and summary injections. Optional session/request IDs allow per-note session counts and duplicate-log removal. Missing identifiers or legacy read levels remain unattributed or unknown; missing files do not count as successful reads. These counters do not establish model adoption.

Run `python3 meta/memory_cli.py dashboard` to generate `记忆交互看板.md` and `meta/memory-dashboard.html` in the configured vault. The page includes retrieval/read/write counts, per-note usage, Git changes, pending files, latency and health checks. Git history can be backfilled; usage starts when event recording is enabled. Retrieval means a note was returned, not necessarily adopted by the model.

Enable **Embed HTML** from Obsidian's community marketplace to use the activity heatmap, search, category filters and sorting inside the note. On macOS, `python3 meta/memory_cli.py dashboard --install-auto-refresh` registers a daily 08:00 job in the system's local timezone. Each run exits after generation; no persistent watcher or polling runs between updates. Events continue to accumulate immediately. Unchanged output and dashboard-only Git backups do not rewrite the page. No model calls, server or CDN are needed. Use `--remove-auto-refresh` to remove the schedule.

Local events and JSON live under `.memory-runtime/` (Git-ignored). They omit raw queries, note bodies and exception messages. Set `MEMORY_CLIENT=Codex` to label callers or `MEMORY_EVENTS_DISABLED=1` to disable recording. Reconnect existing MCP processes to load the instrumentation. Linked vaults also need a `meta/memory_dashboard.py` symlink and their own `.memory-runtime/` ignore rule. See [dashboard setup and metric definitions](docs/dashboard.md).

Zero configuration: clone it and it runs. The default vault root comes from your configuration (see "Vault root resolution" below): set `MEMORY_VAULT_ROOT` or write a local defaults file to point at your own vault; the sample shadow vault shipped in this repository is only reachable when you point at it explicitly. When the five Python entry files are symlinked into another vault's `meta/`, defaults stay relative to that vault; explicit environment variables still take priority.

```bash
git clone https://github.com/<you>/obsidian-agent-memory.git
cd obsidian-agent-memory
python3 meta/memory_cli.py recall "test query" --trace
python3 meta/memory_cli.py overview                    # L1 directory overview
python3 meta/memory_cli.py read <slug> --level L1      # L1 note outline with line numbers
python3 meta/memory_cli.py remember --title my-first-memory --folder Patterns \
    --desc "My first memory" --text "A test memory long enough to be worth storing."
python3 meta/rebuild_index.py            # rebuild Index.md
python3 meta/tests/test_memory_engine.py # regression tests
```

**Bring your own vault**: open this directory in Obsidian (or copy `meta/` into an existing vault), then point the engine at it:

```bash
export MEMORY_VAULT_ROOT=/path/to/your/vault
```

### Vault root resolution (default root and invalid roots)

Roots resolve in this order; an explicit setting always wins:

1. `MEMORY_VAULT_ROOT` / `MEMORY_STUDY_ROOT`;
2. `MEMORY_DEFAULT_VAULT_ROOT` / `MEMORY_DEFAULT_STUDY_ROOT`;
3. a local configuration file: `meta/local_defaults.json` (next to the scripts) or `~/.config/obsidian-memory/local_defaults.json`;
4. the vault that contains the running scripts (a symlinked `meta/` keeps its own vault) — a root marked by `SAMPLE_VAULT.md` (the repository's sample shadow vault) is skipped here;
5. nothing configured → **error plus a trace**, never a silent fallback to the sample shadow vault.

The repository ships **no machine-specific path**: the default root can only come from an environment variable or a local configuration file.

**Configure this machine's default root** (no hook or MCP configuration change needed):

```bash
cp meta/local_defaults.example.json meta/local_defaults.json   # template is in the repo; the real file is .gitignore'd
# then point it at your own paths:
#   { "vault_root": "/path/to/your/vault", "study_root": "/path/to/your/study-notes" }
```

`MEMORY_LOCAL_DEFAULTS_FILE=/path/to/your.json` points at another configuration file (only that file is then used); `MEMORY_DEFAULT_VAULT_ROOT` takes priority over the local configuration file.

**When a root is invalid** (missing, or without vault structure: `Index.md` / `AGENTS.md` / `meta/` and the five memory folders), the CLI exits with code 2 and explains the problem on stderr; MCP returns `error: …`; session hooks stay fail-open (they never block the host) but leave a trace on stderr and in `<vault>/.memory-runtime/failures.log` plus `events/*.jsonl`. The engine never silently switches to another directory and never falls back to the repository's sample shadow vault.

**Codex integration**: local CLI and desktop sessions support AGENTS, MCP, and session hooks. See the [Codex setup guide (Chinese)](docs/codex.md), with copyable [TOML](docs/codex/config.toml.example) and [hooks.json](docs/codex/hooks.json.example) examples.

**Antigravity integration**: bundle as a global plugin under `~/.gemini/config/plugins/obsidian-memory/` (`mcp_config.json`, `rules/AGENTS.md`, and hooks emitting `injectSteps`) so it can be toggled from Customizations. Register only `SessionStart` with `prime` by default; leave `PreInvocation` with `remind` unregistered.

**Sharing across harnesses with symlinks**: point each harness's MCP server and common hooks at the same repository's `meta/`. To retain entry points in a personal vault's `meta/`, symlink `memory_engine.py`, `memory_cli.py`, `memory_mcp.py`, `memory_hook.py` and `rebuild_index.py` to that repository; back up existing files before replacing them. Keep each harness's protocol adapter and write-back `source`. Rule files and adapter scripts can also be symlinked to a centrally maintained location. All harnesses then use the updated engine code; reconnect MCP after changing tool descriptions, and start a new session to load startup rules.

**Register the session hooks** (the following is ZCode's `~/.zcode/cli/config.json` format; use the dedicated examples above for Codex):

```json
{ "hooks": { "enabled": true, "events": {
  "SessionStart": [{ "hooks": [{ "type": "process", "command": "/usr/bin/env",
    "args": ["python3", "<repo>/meta/memory_hook.py", "prime"], "timeoutMs": 4000 }] }]
} } }
```

By default, register only `SessionStart`. For existing integrations, remove only hooks calling `memory_hook.py remind`, preserving unrelated hooks on the same event. Continuous conversations reuse their current context; the agent calls MCP `memory_recall` when information is missing.

**Register the MCP server** (any MCP client, 9 tools):

```json
{ "mcpServers": { "memory-vault": { "command": "uv",
  "args": ["run", "--with", "mcp", "python", "<repo>/meta/memory_mcp.py"] } } }
```

> Tip: to skip per-launch `uv` environment resolution and avoid `uv` cache lock contention with long-lived MCP processes, create a dedicated venv (`uv venv ~/.cache/obsidian-memory-venv && uv pip install --python ~/.cache/obsidian-memory-venv/bin/python mcp`) and point `command` directly at its `python` binary.

## Injection metrics and tool-surface slimming

- **Injection metrics (additive only)**: `meta/injection_metrics.py` folds every injection into recordable numbers (`chars` / `cjk_chars` / `est_tokens` / `items`). The token estimate is named `cjk1+other4` (≈1 token per CJK character, 4 characters ≈ 1 token otherwise, rounded up): it is a **magnitude estimate, not an exact tokenizer**, meant for like-for-like comparisons. Metrics only reach the runtime records (an `injection_metrics` field in the event stream and the hook injection log); **the text injected into the model context is unchanged**.
- **Offline report**: `python3 meta/measure_injection.py` (with `--json` / `--top N` / `--vault <path>`) aggregates injection counts by client, by day and by month, splits resident and on-demand injections, and lists the Top N injected notes. Records written before metrics existed carry no metrics fields; they count as "unmeasured" and are never back-filled from today's vault content.
- **Tool-surface slimming (zero compatibility risk)**: `meta/memory_mcp.py` only compresses tool descriptions and drops the auto-generated display-only `title` key from schemas; **tool names, parameters, types, defaults, `required` and return shapes stay untouched**, so validation and calling behaviour are unchanged. `python3 meta/measure_tool_surface.py` connects to the server over stdio with an MCP client to read the exact `tools/list` result the host receives and breaks the declaration size down per tool (`name` + `description` + `inputSchema`); `--call` invokes every tool once (writes always `dry_run`). Removing or merging tools changes the public interface and is a decision for the operator, not for this repository.

## Performance & tests

- **Pure-Python performance**: zero third-party dependencies, with stat-validated in-memory caches. On December 6, 2026, 60 warm calls alternating six queries against a real ~150-note corpus measured a **5.55 ms median** and **9.13 ms P95** for `recall`. Results depend on corpus, queries and host.
- **92 regression checks** (`meta/tests/test_memory_engine.py`, plus dedicated dashboard and injection-metrics suites) cover the existing engine plus corrections, numeric punctuation and flags, 24 concurrent appends from six processes, entry-level date/source filtering, Chinese body/paraphrase recall, reinjection after updates/compaction, evaluation metrics, symlink entry vault/index isolation, vault root resolution, and lifecycle vitality scoring with sidecar access tracking. Writes use temporary vaults; checks that need real-corpus data are driven by a local, git-ignored calibration file (`meta/tests/real_corpus_cases.json`) and are skipped in a public checkout.
- **Retrieval evaluation**: `python3 meta/evaluate_recall.py` runs 16 fixed cases in a temporary corpus and reports Recall@k, MRR@k, negative-query false positives and forbidden-result hits. Use `--cases <JSON>` for another dataset: `notes` creates a temporary corpus; omitting it reads the configured stores. Cases contain `query` and `expected` slugs, with optional `filters`, `store` and `forbidden` slugs. The current small fixture scores 1 for Recall@3 and MRR@3, with no negative false positives; this is a regression result, not a general semantic benchmark.

### Write and update semantics

- `remember` and `link` serialize read/modify/write transactions using `.memory-engine.lock` in the vault root. Add it to existing vaults' `.gitignore`; do not delete it during use. OS locks are released on process exit. This coordinates cooperating engine processes on one machine, not manual Obsidian edits or cross-machine sync.
- Appends preserve original `created`/`source` and refresh `updated`/`description`. Date and source filters jointly select the initial section and dated append sections, including existing append records; only matching sections contribute lexical evidence and returned excerpts.
- Rare Chinese body phrases can seed recall. Limited search-term normalization and nearby phrase matching support different wording while retaining negative-query checks.
- Hook dedup uses store, path and content revision. Updated notes are reinjected; `SessionStart` clears the session's previous injection state after resume or compaction.

## Known limits (when to move to something stronger)

- Only identical sentences are deduplicated. Paraphrases can be stored twice; similarity supplies conflict candidates and the agent decides the current facts.
- Recall is lexical + graph: a fact buried deep in the body of a note and described with entirely different words can be missed.
- Single-user only: no multi-tenant isolation, no ACLs, no team-wide provisioning (that is [TAM](https://github.com/TencentCloud/TencentDB-Agent-Memory)'s battlefield).

**When to re-evaluate**: once your vault passes roughly 500 notes, or lexical recall visibly starts to fall short → add vector retrieval (Smart Connections / ReMe) or migrate to mnemon/ReMe. Files stay the source of truth either way — migrating is moving a directory.

## License

[MIT](LICENSE)
