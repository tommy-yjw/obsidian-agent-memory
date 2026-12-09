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
| `recall "question"` | Scores by lexical match (rarity-weighted), expands two hops along typed edges, then fuses the results with RRF. Every hit carries its evidence, matched terms and arrival path; supports `--folder / --tag / --since / --until / --source` filters, `--include-expired`, `--max-chars` output budgeting, and `--trace` white-box retrieval trajectory; invalidated/expired notes are downweighted or hidden by default. | Code scores, the agent decides what to use |
| `overview [folder\|slug]` | Deterministically builds an L1 directory semantic-container overview (counts, invalidated count, top tags, hub nodes, recent notes) or a single-note L1 structural outline; paired with `read --level L0\|L1\|L2` and `--max-chars` for progressive loading with zero LLM cost and zero sidecar drift. | Code summarizes structure, agent drills into L2 on demand |
| `remember --title --folder --desc --text` | Sentence-level 4-gram dedup (≥85% skipped as known, 30%–84% surfaced as `possible_conflicts`); supports `--expires YYYY-MM-DD` soft expiration, relative-time guard warnings and `--anchor-time` auto-anchoring; appends or creates notes, backfills frontmatter, rebuilds index and returns neighbour hints. | The LLM writes the content, code dedups and persists it |
| `link A B <type> "why"` | Records a typed edge (entity / causal / temporal / semantic / supersedes); `supersedes` propagates an invalidation marker onto the older note. | The LLM judges the relation, code writes it |
| `distill` | Lists the Sessions that are still raw evidence awaiting distillation. | Code detects, the LLM or a human distils |
| `doctor` | Deterministic vault health check: scans broken `[[wikilink]]`s, expired/superseded notes, missing frontmatter, orphan notes and pending distill count. | Code checks, human or agent cleans up |

```bash
$ python3 meta/memory_cli.py remember --title prefer-rg-for-search --folder Patterns \
    --desc "Always use rg for file search" \
    --text "Always use rg (ripgrep) for file search; remember the --hidden flag for dot-directories."
[receipt] created → …/Patterns/prefer-rg-for-search.md
wrote 1 new entry: …
neighbour hints (may deserve an edge — judge for yourself):
  - [[cli-toolkit-environment]] — …
index: rebuilt
```

## Session hooks (mnemon's lifecycle, reordered by token cost)

| Stage | Event | What happens |
|---|---|---|
| **Prime** | `SessionStart` | Injects the vault location, on-demand loading policy, command usage and the resident preference list (`meta/resident-memory.md` — the file *is* the source of truth, so curating the resident set means editing that file) |
| **Remind (optional)** | `UserPromptSubmit` | Legacy `remind` can inject up to four direct matches plus two typed-relation summaries; it is not registered by default |
| **Nudge (optional)** | Merged into legacy Remind | Can add write-back reminders for explicit preferences, conventions or decisions; by default the agent decides when to persist them |

Any exception is silently swallowed. The optional legacy `remind` command still deduplicates injected notes within a session, suppresses nudges for long pasted/scheduled prompts (>600 chars), and logs locally; these behaviors do not require a per-prompt hook to be registered.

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
| [Mem0](https://github.com/mem0ai/mem0) | `expiration_date` soft expiration, write-time conflict resolution (`ADD/UPDATE/NOOP`) and metadata/date-range filters | Dropped the vector/graph DBs and background LLM auto-extraction (avoiding junk facts); implemented `expires` frontmatter soft-hiding, 30%–84% `possible_conflicts` hints in `remember`, and `recall --tag/--since/--until/--source` |

## Quick start

Zero configuration: clone it and it runs (the vault root is the repository itself, with a fictional sample vault included).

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

## Performance & tests

- **Pure-Python performance** (zero third-party dependencies, no on-disk cache): the engine maintains an in-memory cache validated by `(mtime_ns, ctime_ns, size, ino)` for `Note` objects, the link graph and the 4-gram dedup inverted index, plus substring prefiltering in `_lexical`. On a real ~150-note / 1 MB vault, warm MCP calls take roughly **3–6 ms** for `recall`, **1.4 ms** for `overview`, **0.9 ms** for `read --level L1` and **0.7 ms** for `dedupe` (short-lived CLI runs ~40–70 ms end-to-end).
- **68 regression checks**: fixed fixtures cover multi-term recall, English singular/plural matching, five relation types, the Codex hook protocol, L0/L1/L2 progressive reading, directory overviews, folder/metadata filters, white-box retrieval traces, soft expiration, conflict candidate hints, relative-time guard/auto-anchoring, `max_chars` output budgets, cross-folder append isolation, atomic writes, `doctor` health checks, per-session hook dedup and in-memory stat-cache invalidation. Writes run against temporary fixtures or copies. Real-corpus calibration checks are **skipped automatically** in a sample-only checkout (45 pass, 23 skip).

## Known limits (when to move to something stronger)

- Deduplication is literal (4-gram): the same fact phrased differently will not be detected — that needs semantic vectors.
- Recall is lexical + graph: a fact buried deep in the body of a note and described with entirely different words can be missed.
- Single-user only: no multi-tenant isolation, no ACLs, no team-wide provisioning (that is [TAM](https://github.com/TencentCloud/TencentDB-Agent-Memory)'s battlefield).

**When to re-evaluate**: once your vault passes roughly 500 notes, or lexical recall visibly starts to fall short → add vector retrieval (Smart Connections / ReMe) or migrate to mnemon/ReMe. Files stay the source of truth either way — migrating is moving a directory.

## License

[MIT](LICENSE)
