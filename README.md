# all41n14lla

> [!NOTE]
> **Disambiguation:** This repository is the source of the `all41n14lla` PyPI package (the MCP memory server): the generic, empty engine anyone can install. It ships no one's memories. Your own vault is a separate folder you choose (default `~/.all41n14lla/`).

Portable memory for AI agents. Markdown on your disk. Speaks MCP.

[![Tests](https://github.com/bludragon-ai/all41n14lla/actions/workflows/test.yml/badge.svg)](https://github.com/bludragon-ai/all41n14lla/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/all41n14lla.svg)](https://pypi.org/project/all41n14lla/)
[![Python](https://img.shields.io/pypi/pyversions/all41n14lla.svg)](https://pypi.org/project/all41n14lla/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Status:** `v0.3.0`. It makes saving and forgetting safer: an agent can no longer erase your rules or crowd them out of an answer, `forget` also clears the deleted text out of the index and says so when it could not finish, and `devour` shows the full text before it is saved. (0.2.3 added the second view, `answers` on a memory; 0.2.1 and 0.2.2 are docs, examples and fix releases over 0.2.0.) The 0.2.0 release adds type-aware retrieval, `wire`, `reincarnate`, `devour`, `evolve`, an optional persona/`identity` layer, and a `guard_output` repetition guard on top of 0.1.0. The engine is real: SQLite + FTS5 index, MCP stdio server, four-type storage, live watchdog reconciliation, deterministic constraint floor on recall. The full pytest suite passes in CI on Python 3.11–3.14 (no hard-coded count here — counts drift; CI is the source of truth). Install from PyPI below.

## The problem

Agent memory is broken in five specific ways: models forget mid-session, hosted memory stores trap your data, memory does not cross agents, most stores are opaque blobs you cannot audit, and nothing works offline. The dominant "fix" — jam more context into the prompt — treats the language model as a storage engine. It is not one. It is a reasoning engine. Storage belongs on disk.

## What this fixes

Memory should live where you can read it, back it up, grep it, diff it in git, and open it in a text editor. It should speak a protocol every MCP-capable client already supports, so swapping agents does not mean rebuilding your memory. It should be typed, because different kinds of memory deserve different retrieval policies.

`all41n14lla` stores memories as markdown files on your disk, indexes them locally with SQLite + FTS5, and exposes them over MCP stdio. Claude Code, Claude Desktop, Cursor, and anything else that speaks MCP gets `remember`, `recall`, `forget`, `inspect`, and `consolidate` for free. No SDK lock-in. No vendor cloud. No round trip. Your vault is yours.

**Where it's going:** memory built like a brain — the literal ledger you have today (exact, auditable), plus a planned, opt-in associative index that recalls by meaning (planned, not built yet), the two cross-auditing each other so the memory notices when it disagrees with itself. Design: [docs/TWO-BRAINS.md](docs/TWO-BRAINS.md) · Elevator answers: [docs/PITCH.md](docs/PITCH.md)

## Predator — devour a path, gain what it knows

The second thing the slime learns: eat something, gain its abilities. But only what he chooses
to eat. `all41n14lla devour <path>` reads **one** file or directory, proposes what it found as a
numbered table, and **writes nothing until you accept**:

```
$ all41n14lla devour ./docs
《Notice.》 Predator: analyzing ./docs …
  #  type        preview                                           where
  1  concept     Diner Ops — How the front desk runs when nobody…  README.md:1
  2  constraint  Never text a client after 9pm.                    README.md:6
  3  concept     app.py: Booking engine: one function, one calendar app.py:1
《Report.》 Nothing devoured. Re-run with --accept all or --accept 1,3 to consume, or -i to choose one by one.

$ all41n14lla devour ./docs --accept 1,2
《Confirmed.》 Knowledge [README.md] devoured · README.md:1
《Confirmed.》 Skill [README.md · rule] devoured · README.md:6
《Report.》 2 memories gained; the meal is episode 3f1c9a2e.
```

What it proposes is deterministic and explainable — no model in the loop, so the same folder
always yields the same table and the tests can pin it. Markdown: the title and first paragraph
become a concept; every line that starts with *never / always / must not / do not* becomes a
constraint. Code: the module docstring becomes a concept. Binaries, generated directories
(`node_modules`, `dist`, `.git`, …) and files over 200 KB are skipped and counted, never read.

Every memory it writes carries `source` and `source_hash` in its own frontmatter, so *where did
this come from?* is answered by the file itself. A file already devoured, unchanged, is not
proposed again.

## Forget with a receipt — verifiable erasure

Right-to-erasure is a request someone has to *answer*, not just perform. Every `forget` removes
the file and the index rows, then writes a receipt into `.all41n14lla/erasures/` — what was
deleted (ids, paths and a hash of each content, so the receipt can vouch for what went without keeping
it), how many, when, a re-scan of the vault proving zero remain, and whether the index files were
scrubbed too (`index_scrubbed`, and `scrub_problem` when not). If anything is left, `forget` says
"not finished" and what to do. If another program held the index, close it and run `reconcile`: it
scrubs the index, exits 1 if it still cannot, and writes a follow-up record next to the receipts it
settles. A receipt is never changed.

A file or folder of the vault that cannot be read may hold a copy, so the receipt names it (`unread`) and
the erasure is not finished. A broken note that still has the id in its `id:` field, or the erased
`source`, counts as a copy that is left (`remaining`). If its front matter cannot be read and has the id
anywhere else, it may be a copy (`unread`). A markdown file that is simply no note does not matter, even
when it mentions the id or links to it.

An agent cannot forget your rules. Over MCP, `forget` refuses every constraint the agent did not save
itself, and every note that shares its id with one. It answers with the command you can run instead, or
with the file to delete by hand when the id has characters a terminal does not show.
`forget` also refuses, before it deletes anything, when no receipt can be written, when the index cannot be
changed, or when either would be written through a link that leads out of the vault.

A note that is a link loses its index rows. A linked file outside the vault is not read and stays, and
the receipt names the link (`linked_files_left`) and says if it leads to no file (`gone`). A file inside
the vault that holds the same note is a copy like any other: `forget` deletes it, and the question
before it says so. With `--yes` there is no question, so `forget` stops when such a file is a rule of yours
that you did not name. `--source` cannot check linked notes, because the source is in the file it does not
read. It lists their ids so you can forget them one by one.

```
$ all41n14lla forget --source '*.md'
《Notice.》 2 memories from '*.md':
  concept    7b40e1f7  Docs — New here? Start with…
  concept    fc54c115  One and Done — the self-compounding memory design…
Erase them? [y/N]: y
《Report.》 Erased 2. Re-scan for '*.md': 0 remain. Receipt: ~/.all41n14lla/.all41n14lla/erasures/2026-12-25T052304+0000-_.md.json
```

`--source` takes the source as the note holds it: the path inside the folder you devoured (`README.md`, not
`./docs/README.md`), a directory prefix of it, or a glob (`*.md`). With that, the four
questions a reviewer asks all have an answer on your disk: **what does it know** (`evolve`),
**where did each memory come from** (`source` in every devoured file), **who can see it** (only
what you wired, on this machine), **can you prove you deleted it** (the receipt).

## Evolve — what it has become

```
$ all41n14lla evolve
《Report.》 Tier: Great Sage — drafts and stages on its own; sends, spends, deletes, deploys stay yours.
```

Read-only. The tier is earned by episodes remembered (Sage → Great Sage at 10 → Wisdom King
Raphael at 100) and the report says plainly what each tier may do. It is the mirror, not the
dial — nothing widens on its own.

## How it works

Four node types, one vault, type-aware retrieval.

- **Concepts** — stable ideas and definitions. Long-lived. Surfaced when their topic comes up.
- **Patterns** — repeated behaviors. Derived from episodes, not written directly. Promoted when the repetition crosses a threshold.
- **Episodes** — specific events. High volume. Decay fast, because most stop mattering once the situation is over.
- **Constraints** — hard rules. Never decay. Always surfaced when their tags overlap the query. Non-negotiable. (A rule an agent saved with more than four tag words needs two of them in the query.)

Each lives in its own folder (`concepts/`, `patterns/`, `episodes/`, `constraints/`). Each is a markdown file with YAML frontmatter. You can edit them by hand — the `watchdog` observer reconciles changes into the index. Hand-editing is a supported workflow, not a workaround.

Retrieval is not one ranking function over one bucket. Concepts rank by match score plus tag overlap. Patterns add a moderate recency boost. Episodes add a stronger one (30-day half-life decay). Constraints whose tags overlap the query are **always** returned, regardless of match score — hard rules are not allowed to silently drop out of a recall. The one exception is a rule an agent saved with more than four tag words: it needs two matching words, so that it cannot turn up everywhere.

The constraint guarantee is **deterministic context injection, not a ranking**: a separate, uncapped code path keyed on tag overlap (stem-aware), exempt from the result limit, returned in the top slots. Stated precondition: it is tag-scoped — an untagged constraint, or a query with no overlapping terms, will not trigger it. Notes an agent saved cannot crowd such a rule out either: of your own rules that match by their words and missed the limit, the best three are added at the end. `all41n14lla doctor` reports untagged constraints and tag hotspots so the precondition is observable, not a gotcha. The floor caps at 50 injected rules to protect the caller's context window. Full architecture: [docs/architecture.md](docs/architecture.md).

## Architecture

A code map of 0.2.0 (release 0.2.0). Every claim below points at the file that makes it true.

### Components

Two front doors share one engine. The CLI calls the engine directly; it does not go through the MCP server.

| Component | File | What it does |
| --- | --- | --- |
| MCP server | `src/all41n14lla/server.py` | A `FastMCP` server over stdio (`mcp.run()`). Seven tools: `identity`, `guard_output`, `remember`, `recall`, `forget`, `inspect`, `consolidate`. Vault is `$ALL41N14LLA_VAULT`, else `~/.all41n14lla/`. |
| CLI | `src/all41n14lla/cli.py` | Typer app, installed as the `all41n14lla` script (`pyproject.toml`). `serve` starts the MCP server; `remember`, `recall`, `forget`, `inspect`, `reconcile`, `doctor` act on the vault directly; `init`, `reincarnate`, `devour` and `wire` set up or fill a vault; `evolve` and `persona` are read-only reports; `consolidate` prints a not-yet-built notice, like the MCP stub; `version` prints the version. |
| Node model | `src/all41n14lla/engine/nodes.py` | `MemoryNode` and the four `NodeType`s. Reads and writes markdown with YAML frontmatter via `python-frontmatter`, including optional `source` and `source_hash` provenance. A note is a regular file of at most 5 MB with at most 64 KB of front matter, without YAML aliases and at most 20 levels deep. |
| Index | `src/all41n14lla/engine/storage.py` | SQLite at `<vault>/.all41n14lla/index.db`, WAL mode. Tables: `nodes` (id, type, path, timestamps, `stale`, `decay`, `source`), `nodes_fts` (FTS5 over `content`, `tags` and `answers`, Porter tokenizer), `edges` (pair weights). `reconcile()` rebuilds `nodes` and `nodes_fts` from the markdown folders; it does not rebuild `edges`, but removes those to an id without a note. |
| Lexical search | `src/all41n14lla/engine/search.py` | FTS5 `MATCH` with BM25, score negated so higher is better. Reads each hit's content back from its markdown file. |
| Retrieval | `src/all41n14lla/engine/retrieval.py` | The constraint floor plus per-type rescoring. Pure stdlib math over the index. |
| Verified recall | `src/all41n14lla/engine/verify.py` | Opt-in relevance filter. Backend `ollama` (default, `llama3.2:3b` on `localhost:11434`) or `typesafe` (`ALL41N14LLA_VERIFY_BACKEND=typesafe`). |
| Watcher | `src/all41n14lla/watcher.py` | A `watchdog` observer started by `serve`. Upserts on create and modify, drops index rows on delete, both on move. Only `<vault>/<type-folder>/*.md` counts. |
| Repetition guard | `src/all41n14lla/guard.py` | `RepetitionGuard`, behind the `guard_output` tool. Splits streamed text into sentence or line segments and stops at the first segment (12 or more normalized characters; shorter ones are never checked) whose similarity to an earlier one (the higher of a `difflib.SequenceMatcher` ratio and word overlap, over the last 150 characters by default) reaches the threshold (0.82 by default). Letter comparison has a fixed budget per text; past it, only the last 8 segments get it. The budget counts the real work, so text made to be slow ends it sooner. |
| Persona | `src/all41n14lla/persona.py` | Optional `PERSONA.md` in the vault, returned by the `identity` tool. |
| Erasure | `src/all41n14lla/erase.py` | Deletes nodes and writes a JSON receipt to `<vault>/.all41n14lla/erasures/`. Called by CLI `forget` and the MCP `forget` tool. `reconcile` adds a follow-up record when it settles one. |
| Ingest and setup | `devour.py`, `reincarnate.py`, `evolve.py`, `wire.py` (all in `src/all41n14lla/`) | CLI-only. `devour` proposes memories from one path and writes only what you accept. `wire` adds the server block to client configs. |
| Shown text | `src/all41n14lla/shown.py` | `visible`: removes the characters a reader cannot see. `devour` uses it before it proposes, the CLI before it prints, `forget --source` to match a source as it is shown. |
| Redaction | `src/all41n14lla/redact.py` | PII masking for benchmark report excerpts (`benchmarks/verified_recall.py`). |

```
  MCP client (Claude, Cursor, ...)            shell
          | JSON-RPC over stdio                 |
          v                                     v
  server.py  (FastMCP, 7 tools)           cli.py  (Typer)
          |                                     |
          +------------------+------------------+
                             v
          engine/retrieval.py   constraint floor + per-type rescore
          engine/search.py      FTS5 MATCH, BM25
          engine/verify.py      opt-in judge (ollama | typesafe)
                             |
          engine/storage.py  <---- watcher.py (watchdog, while `serve` runs)
             SQLite index: nodes | nodes_fts | edges                ^
                             |                                      |
          engine/nodes.py    MemoryNode <-> markdown + frontmatter  |
                             v                                      |
  <vault>/concepts/  patterns/  episodes/  constraints/  *.md  -----+
  <vault>/.all41n14lla/index.db   (derived; `reconcile` rebuilds nodes + nodes_fts)
```

### One `remember` call (MCP)

`server.py:remember(type, content, tags, links, answers)`

1. Resolve the vault and fail if it does not exist (`_require_vault`). `type` is required.
2. Build a `MemoryNode` with a fresh `uuid4` id and UTC `created` / `updated` (`engine/nodes.py`).
3. Write the markdown first: `<vault>/<type>s/<id>.md` (`MemoryNode.write`).
4. Index it: `Storage.upsert_node` does an `INSERT ... ON CONFLICT(id) DO UPDATE` on `nodes`, replaces the `nodes_fts` row, and commits (`engine/storage.py`).
5. If the node is an episode with `links`, `increment_edges` adds 1.0 to the weight of every unique pair of linked ids that have a note, stored in canonical order (smaller id first).
6. Return `{id, type, path, tags, dropped_tags}`. Common words such as "the" are taken out of tags; a tag over 40 characters, or past 16 words in all, is not saved and is named in `dropped_tags`.

`answers` is the second view of a memory: two to four questions it answers, in the asker's words rather than the note's (`"when is the car due for service?"` for a note about an oil change). They are stored in the file's frontmatter and indexed with the content, so recall can match the question as well as the note. It is optional and it is still plain FTS5, with no embeddings. `benchmarks/second_view.py` measures it: on 40 memories, paraphrased queries went from 0.625 to 1.000 recall@5, and direct queries stayed at 1.000 (small, synthetic; limits are in the script).

While `serve` is running, the watcher also sees the new file and upserts it again. That is harmless because the write is an upsert (`watcher.py` docstring).

### One `recall` call (MCP)

`server.py:recall(query, type=None, limit=10, verify=False)` calls `engine/retrieval.py:retrieve`:

1. Read the first `MAX_QUERY_CHARS = 5000` characters of the query and tokenize them into lowercase runs of letters and digits, any script, written to mirror FTS5's tokenizer so short and symbol tags trigger the floor as indexed (code comment on `_TOKEN_RE`).
2. Constraint floor, when `type` is unset or `constraint`: a column-scoped FTS5 match on `tags` for any query token, restricted to constraints, with no rank cutoff. Your own rules come first (no `source`), then devoured ones, then the agent's (`source: mcp`). Inside each group: first the rules with more words of the question in their tags (by stem, without stop words), then words that fewer of your own rules have, a shorter text, a later change. BM25 has no say here, because an agent could shift it with notes of its own. Capped at `FLOOR_CAP = 50`; the index does the ranking, so only the files of the rules that come back are read. A rule of the agent needs a match on more than a stop word such as "the", "uses" or the "don" of "don't" (`STOP_WORDS`, in any form). With more than `AGENT_TAG_WORDS = 4` tag words it needs two different words of the question, so a net of everyday tags does not bring it into every answer. Two forms of one word count once. A question with one such word can only hit once, and then one is enough. Of a question with more than `ORDER_WORDS = 32` such words, 32 are counted for the order. Which rules fit is decided with all of them.
3. Lexical pool: `search.py` quotes every term, joins them with `OR`, and pulls up to `LEXICAL_POOL = 200` hits by BM25, optionally filtered by type. Rows whose file is gone or broken are skipped.
4. Rescore (`_rescore`). Every type gets a tag bonus of `1 + 0.25 x min(tag tokens overlapping the query, 2)`. Episodes are multiplied by a 30-day half-life decay. Patterns are multiplied by `0.6 + 0.4 x` a 90-day half-life decay. Concepts and constraints get no time term. Age comes from `created`. A missing `created` is parsed as "now", so when `created` is within 2 minutes of now and the file's mtime is more than 2 minutes older, the mtime is used instead (`_age_days`).
5. Merge: floor items first, then rescored hits not already in the floor, up to `limit` lexical results (1 to 50 over MCP). Floor items do not count against `limit`. Then, at the end, up to `RULES_BY_WORDS = 3` of your own rules that match a word of the query (no stop word) and are not in the list yet: in the order of step 2. On top they would push the right answer down: `benchmarks/second_view.py` shows it.
6. The server returns `{id, type, content, tags, links, answers, path, score, floor, source, created}` for each hit, and `floor_overflow` when rules were cut.
7. With `verify=True`, `engine/verify.py` judges each non-floor hit and drops the irrelevant ones. Floor items are never judged. On any failure (no key, timeout, non-2xx, bad response, or more than 10 seconds for all hits together) it returns the unfiltered hits with `verified: false` and a one-line `verify_reason`.

### Design choices, and where the reason is written down

- **Markdown is canonical, SQLite is derived.** The `nodes` and `nodes_fts` tables can be deleted and rebuilt with `reconcile` (`engine/storage.py` module docstring). Search reads content back from the file, not from the index (`engine/search.py`).
- **Multi-word queries use `OR`, ranked by BM25.** Implicit `AND` returned nothing when the words were spread across different notes. Quoting each term also stops user text from injecting FTS5 operators (`_sanitize` docstring in `engine/search.py`).
- **Hard rules ride a separate path.** A weak lexical match cannot drop a tagged constraint, and the 50-rule cap protects the caller's context window (`engine/retrieval.py` module docstring).
- **WAL mode, one process.** The index is "intended for single-process use" and opened in WAL mode so readers never block writers (`engine/storage.py` docstring).
- **`forget` needs at least 8 characters of the id.** A blank id turned into `LIKE '%'` would match every node (comment in `server.py:forget`). A short id that starts several ids is refused, also when it is the whole id of one of them, because any file can take the first 8 characters of another note as its id. `forget --exact` means that one note.
- **`mcp` is pinned below 2.0.** `mcp.server.fastmcp` was removed in 2.x (`tests/test_mcp_handshake.py` docstring).
- **Verified recall is off by default.** A local benchmark of the ollama judge found a strict prompt dropped relevant memories and a lenient one filtered almost nothing (10% of hits), either way at about 19 s per query against 47 ms raw (`design/CANDIDATE-memory-sideagent.md`). When it is on, any judge failure returns the unfiltered hits instead of failing the call (`engine/verify.py` docstring).
- **Provenance lives in the file.** `source` and `source_hash` are frontmatter fields, so "where did this come from?" is answered without a side database (comment in `engine/nodes.py`).
- **Ingest is consent-scoped and deterministic.** `devour` proposes and writes nothing until you accept; no model is in the loop, so proposals are reproducible (`devour.py` docstring).
- **`wire` is non-destructive by default.** It backs up each config before changing it and reports a conflicting entry instead of overwriting it; `--force` replaces a conflict for JSON clients only. It appends TOML for Codex because the stdlib cannot write TOML (`wire.py` docstring).

### Known gaps in 0.2.0

- `consolidate` returns a stub status, and `engine/pathways.py` holds only a docstring. The `edges` table is written but nothing promotes patterns from it yet.
- `increment_edges` pairs the ids in `links` that have a note; it does not check that they are concepts.
- The MCP `forget` tool deletes by id only, and never your own rules; erasing by `--source` is CLI-only. Both go through `erase.py` and write a receipt. If the node's file is already gone, only the index row is removed and no receipt is written, unless a broken copy is left or something in the vault cannot be read.
- A note that is broken or over 5 MB cannot be forgotten. Fix it, or delete the file yourself and run `reconcile`.
- Two files with the same id share one index entry, and the one indexed last wins. A file somebody else puts in your vault with the id of your rule can hide that rule from `recall`. No MCP tool can write such a file.
- Text deleted by 0.2.3 or earlier can stay in unused parts of `index.db`. To be sure, close every client, delete `index.db` and run `reconcile` (this loses the edge weights).
- A rule you wrote with a `source` of your own ranks with the devoured ones.
- An agent can still tag its rule with common words such as "file" or "send", and it then comes up often. It ranks below yours and is marked `source: mcp`.
- Every matching rule is ranked in the index: 5,000 of them, with 16 tags each, take about 0.4 seconds per recall. Look at the count before you `devour --accept all`.
- `forget` looks at the `.md` files of the vault and at what an editor left of them: any file with `.md` in its name that is not a longer extension, such as `x.md~`, `#x.md#`, `x.md.bak`, `x.MD` or Vim's `.x.md.swp`. It does not look for the text in other files, such as an export or a zip.
- Edge weights live only in the index. `reconcile` does not rebuild `edges`, so deleting `index.db` loses the co-occurrence weights.
- The watcher has no startup scan. Edits made while `serve` is not running reach the index through `all41n14lla reconcile`.

### How it is tested

`pytest -q` (config in `pyproject.toml`, `pythonpath = ["src"]`). At release 0.2.0 on Python 3.13: **170 passed** across 20 test files. CI runs the same command on Python 3.11, 3.12, 3.13 and 3.14 (`.github/workflows/test.yml`), with `ruff` as a non-blocking step.

| Area | Files | Tests |
| --- | --- | --- |
| Retrieval and search | `test_retrieval.py`, `test_search.py`, `test_cli_recall.py` | 29 |
| Verified recall | `test_verify.py`, `test_verify_typesafe.py` | 40 |
| MCP server | `test_server.py`, `test_mcp_handshake.py` | 13 |
| Index, nodes, pathways, watcher | `test_storage.py`, `test_nodes.py`, `test_pathways.py`, `test_watcher.py` | 18 |
| CLI, setup and ingest | `test_cli.py`, `test_reincarnate.py`, `test_devour.py`, `test_evolve.py`, `test_wire.py`, `test_persona.py` | 53 |
| Erasure, guard, redaction | `test_erase.py`, `test_guard.py`, `test_redact.py` | 17 |

The verify tests never reach a real endpoint: TypeSafe tests use `httpx.MockTransport`, a test key set in the environment, and a stubbed `subprocess.run` for the keychain path; ollama tests monkeypatch the judge. `test_mcp_handshake.py` spawns `python -m all41n14lla serve`, does a real JSON-RPC `initialize` and `tools/list` over stdio, and asserts the exact seven-tool set.

## Install

One command — install, create the vault, wire every MCP client you have:

```bash
pipx install all41n14lla && all41n14lla reincarnate && all41n14lla wire
```

The same thing as three readable steps:

1. **Install** — `pipx install all41n14lla` (verify: `all41n14lla version`)
2. **Reincarnate** — `all41n14lla reincarnate` asks eight plain questions and your answers become the assistant's first memories (or `all41n14lla init` for an empty vault, no questions)
3. **Wire your clients** — `all41n14lla wire` (or `reincarnate --wire` to do both at once) detects Claude Code, Claude Desktop, Cursor, Gemini CLI, and Codex CLI and adds the server to each config. Idempotent, backs up any config it touches, `--dry-run` previews without writing.

> `wire` ships in 0.2.0 — on an older `0.1.0` install, paste the config block from [Client config](#client-config) instead.

Python 3.11+ works; 3.13 is what I develop against. Working from a clone? See [CONTRIBUTING.md](CONTRIBUTING.md#getting-set-up).

## First run

```bash
all41n14lla init                                   # scaffolds ~/.all41n14lla/ (hidden dotfile vault)
all41n14lla remember concept "sqlite fts5 uses the porter tokenizer by default"
all41n14lla recall "sqlite tokenizer"
all41n14lla doctor                                 # verify environment + vault health
```

The default vault is `~/.all41n14lla/` — a hidden per-user dotfile. Pass `--path ~/memory` (or any other path) if you prefer a visible vault, e.g. one you open in Obsidian. Every CLI command also honors `ALL41N14LLA_VAULT`, so run `export ALL41N14LLA_VAULT=~/memory` once and you can drop `--vault` from each call — the MCP server reads the same variable, so the CLI and the server always agree.

Other commands: `forget <id>`, `reconcile` (rebuild the index from disk), `inspect <query>` (node details + co-occurrence neighbors), `consolidate` (stub, lands in v0.2), `wire` (auto-configure MCP clients), `version`, `serve`.

## Reincarnation — the setup

In the first episode of *That Time I Got Reincarnated as a Slime*, the protagonist dies and every
stray last thought is confirmed back to him as a skill: *"I don't want to feel pain"* becomes
`[Resist Pain]`; *"I want to be wise"* becomes `[Great Sage]`. He wakes in a dark cave with those
skills and a voice that answers when asked.

That is what a first run should be. Not "enter your name" — *what do you keep re-explaining, what
must it never do, what are you trying to make happen.* `all41n14lla reincarnate` asks eight plain
questions. Each answer becomes a memory the assistant is born with: the "never"s become
**constraints** (they never decay and are always surfaced when relevant), the facts become
**concepts**, and the name you give it brings the persona online.

```
$ all41n14lla reincarnate
《Notice.》 Vital signs lost. Beginning reincarnation.
《Confirmed.》 Unique skill [Great Sage] acquired. It answers to Aster.
《Confirmed.》 Knowledge [Persistent Memory] acquired.
《Confirmed.》 Skill [Resist Outbound] acquired.
《Confirmed.》 Skill [Resist Deletion] acquired.
《Confirmed.》 Knowledge [North Star] acquired.
《Confirmed.》 Skill [Working Shape] acquired.
《Confirmed.》 Extra skill [Predator] available. Nothing is devoured without consent.
《Report.》 You wake in a cave. It is dark. Aster is online.
Vault: ~/.all41n14lla · 6 memories. Next: `all41n14lla wire` connects Aster to every AI on this machine.
```

Three promises, each one a test in `tests/test_reincarnate.py`:

- **Nothing is invented.** An unanswered question yields no memory. The transcript says *skipped, not invented*.
- **Nothing is read from your disk.** Reincarnation writes only what you typed. Ingesting your files is a separate, consent-scoped act.
- **Every line is backed by a file** you can open: one markdown file per skill, plus the birth itself as the first episode, linked to all of them.

Non-interactive: `all41n14lla reincarnate --answers answers.json` (a JSON object keyed by
`reexplain`, `never_without_asking`, `never_touch`, `north_star`, `wears_out`, `address`, `tone`, `name`).

## Open it in Obsidian

The store is plain markdown with YAML frontmatter, so [Obsidian](https://obsidian.md) opens it as is. The core Bases plugin turns it into a sortable table, with no plugin from this package.

```bash
all41n14lla init --path ~/memory                     # a visible store (or reuse yours)
all41n14lla remember concept "sqlite fts5 uses the porter tokenizer by default" --vault ~/memory
cp examples/obsidian/memory.base ~/memory/           # from a clone of this repo
```

1. In Obsidian, choose **Open folder as vault** and pick `~/memory`.
2. Turn on **Settings > Core plugins > Bases** if it is off.
3. Open `memory.base`.

You see four table views over `concepts/`, `patterns/`, `episodes/` and `constraints/`: **All memories** (newest first, with type, tags, days since update, decay, stale, source), **By type** (grouped by `type`), **Constraints** and **Stale**. Each row is one memory file; click it to read or edit the note; while the MCP server is running, its watchdog reconciles the edit into the index. The columns are the frontmatter keys the package writes (`type`, `tags`, `created`, `updated`, `stale`, `decay`, `source`). The base file is a view only; the package never reads it. The index lives in the hidden `.all41n14lla/` folder, which Obsidian does not show.

## Optional persona

A vault works with no persona at all — this is opt-in, not required.

```bash
all41n14lla init --path ~/memory --name "Aster" --address "Captain" --tone "calm and direct"
all41n14lla persona --vault ~/memory     # print the persona back
```

This writes `PERSONA.md` into the vault and exposes it over MCP as the `identity` tool, which any attached client can call at session start to pick up the voice, the address, and the tone — without hardcoding a personality into the client itself. `identity` returns `{"vault": str, "persona": str | null}`; a vault with no persona set just returns `null`, and the client falls back to speaking plainly.

## Repetition guard

The `guard_output` MCP tool cuts a model's streamed output the moment a sentence or list item substantially repeats something already said in the same response — the failure mode local/smaller models hit more often than frontier ones. It uses normalized sequence and word-overlap similarity (default threshold `0.82`) and returns `{text, loop_detected, match, weaker_check}`; `text` is everything safe to keep. `weaker_check: true` means the text was too long to compare in full: past roughly the first 20 KB, a line is compared by letters with the last 8 lines and by whole words with older ones. Tune it at server start: `all41n14lla serve --repetition-threshold 0.9 --repetition-window-chars 200` (at most 2000), or turn it off entirely with `--no-repetition-guard`. This is a runtime cutoff, not a fine-tuning fix — it stops a detected loop and preserves the usable output generated before it. The underlying `RepetitionGuard`/`guard_text`/`guard_stream` helpers in `all41n14lla.guard` work standalone too, outside any MCP client.

## Verified recall with TypeSafe (optional)

`recall(query, verify=True)` post-filters the hits through a relevance judge and drops the ones judged irrelevant. Off by default; the normal recall path never loads it. Constraint-floor hits are never judged or dropped.

Two backends, picked by `ALL41N14LLA_VERIFY_BACKEND`:

| Backend | Judge | Cost | Extra per-hit field |
| --- | --- | --- | --- |
| `ollama` (default) | local `llama3.2:3b` answers RELEVANT / IRRELEVANT, one call per hit | free, local | none |
| `typesafe` | [TypeSafe](https://docs.typesafe.ai) Jev answers one [Noul](https://docs.typesafe.ai/primitives/noul) per hit: the probability the memory is relevant to the query | paid per input token | `relevance` (0 to 1) |

```bash
export ALL41N14LLA_VERIFY_BACKEND=typesafe
export TYPESAFE_API_KEY=...            # or, on macOS, keep it in the login keychain:
security add-generic-password -s TYPESAFE_API_KEY -a "$USER" -w   # prompts for the key
export ALL41N14LLA_VERIFY_THRESHOLD=0.5   # optional; keep hits with p >= this
export ALL41N14LLA_TYPESAFE_MODEL=jev-1.13.0   # optional; default jev-latest
```

How the TypeSafe backend works:

- **One request per recall.** All non-floor hits for a query go to `POST https://api.typesafe.ai/v1/systemone` as one Noul question each (`state = {"search_query": ...}`, each question carries its memory in structured `instructions`, content capped at 2,000 chars). Jev evaluates the questions in parallel; a split into more requests happens only if a recall would pass the per-request context budget.
- **Threshold 0.5 by default.** The Noul docs give 0.5 for decisions where a false yes and a false no cost about the same; here, keeping one noisy memory and hiding one useful one are roughly even. Lower it (e.g. `0.3`) to favour recall, raise it to favour precision. Pin `ALL41N14LLA_TYPESAFE_MODEL` to a versioned id once you tune it, since `jev-latest` moves.
- **No new dependency.** It speaks the documented HTTP API with `httpx`, which the base install already has. No SDK, no extra.
- **Never breaks recall.** No key, timeout (8 s for a request, 10 s for the whole pass), network error, any non-200 (401, 422, 429, 529...) or a malformed answer returns the unfiltered hits with `verified: false` and a one-line `verify_reason`. There are no retries: a rate-limited recall degrades instead of waiting.
- **The key stays secret.** Read from `TYPESAFE_API_KEY`, else the macOS login keychain (`security find-generic-password -s TYPESAFE_API_KEY -w`). It only ever goes in the `Authorization` header; reasons are fixed strings, never an echoed exception.

## Client config

`all41n14lla wire` writes all of this for you (and `wire --dry-run` shows you exactly what it would write). To wire a client by hand instead, this is the shape.

**JSON clients** — Claude Code (`~/.claude.json`), Claude Desktop (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS), Cursor (`~/.cursor/mcp.json`), and Gemini CLI (`~/.gemini/settings.json`) all take the same block under the `mcpServers` key:

```json
{
  "mcpServers": {
    "all41n14lla": {
      "command": "all41n14lla",
      "args": ["serve"]
    }
  }
}
```

**Codex CLI** (`~/.codex/config.toml`) uses TOML — note the underscore in `mcp_servers`:

```toml
[mcp_servers.all41n14lla]
command = "all41n14lla"
args = ["serve"]
```

Using a non-default vault? Add an env entry — `"env": {"ALL41N14LLA_VAULT": "/path/to/vault"}` in JSON, or an `[mcp_servers.all41n14lla.env]` table with `ALL41N14LLA_VAULT = "/path/to/vault"` in TOML. If a client launches with a restricted PATH (Claude Desktop does), use the absolute binary path from `which all41n14lla` as `command` — `wire` does this automatically.

Transport is stdio. One process, one client. The server exposes `remember`, `recall`, `forget`, `inspect`, `consolidate`, `identity`, and `guard_output` as MCP tools.

## Comparison

Every claim below was verified against the tool's current README or docs at the time of writing.

| Tool                           | Markdown-native | Typed retrieval (4 node types) | Deterministic constraint surfacing | User-owned local vault | Offline-first | MCP-native | Embeddings | License    |
| ------------------------------ | --------------- | ------------------------------ | ---------------------------------- | ---------------------- | ------------- | ---------- | ---------- | ---------- |
| **all41n14lla**                | Yes             | Yes (concept/pattern/episode/constraint) | **Yes** — measured 20/20 vs BM25's 3/20 (0.2.2) ([benchmark](docs/comparison.md#benchmark--constraint-recall-under-noise)) | Yes          | Yes           | Yes        | No (deliberate)  | MIT        |
| **Basic Memory**               | Yes             | Partial (observations + relations, not 4 fixed types) | No (ranked retrieval only) | Yes (local-first; optional paid cloud sync) | Yes | Yes | Yes (FastEmbed, hybrid FTS + vector) | AGPL-3.0 |
| **MemPalace**                  | No (verbatim text + SQLite + ChromaDB) | Partial (wings/rooms/drawers hierarchy) | No (vector ranking) | Yes | Yes       | Yes        | Yes (local, ChromaDB default) | MIT |
| **mem0**                       | No (pluggable vector DB) | Partial (user/session/agent levels) | No (similarity ranking) | Only in library mode; cloud and self-hosted are the pitched paths | Library mode only | No (not MCP-native; LangGraph/CrewAI integrations) | Yes (OpenAI `text-embedding-3-small` default) | Apache-2.0 |
| **MCP Memory (reference)**     | No (JSONL file) | No (user-defined entity types, no enforced taxonomy) | No (text search) | Yes (local JSONL) | Yes | Yes | No (text search only) | MIT |

Read the full comparison in [docs/comparison.md](docs/comparison.md).

## Roadmap

- **v0.1 (shipped)** — four node types, markdown on disk, SQLite + FTS5 index, MCP stdio server, watchdog reconciliation, CLI (`init`, `serve`, `doctor`, `remember`, `recall`, `forget`, `reconcile`, `version`). Lexical search only.
- **v0.2 (shipped, 0.2.0 on PyPI)** — type-aware retrieval: the deterministic constraint floor, per-type rescoring with tag-overlap bonus, 30-day-half-life episode decay, `doctor` floor diagnostics. Pattern promotion (`consolidate`) remains a stub — honestly: the co-occurrence signal it needs (the `edges` table) only fills when episodes carry explicit `links`, and a body-mention extractor does not exist yet.
- **v0.3 (0.3.0)** — safer saving and forgetting: your rules stay yours, erasures that say when they are not finished, and note text that cannot change your terminal. The full list is in the [changelog](CHANGELOG.md).
- **Later** — pattern promotion over a real co-occurrence signal + tag-scoped recall (`tags=[...]` filter) for multi-team shared-memory use.
- **Planned, opt-in only** — recall by meaning (embeddings), off by default and never a hard dependency; the markdown files stay the source of truth (design: [docs/TWO-BRAINS.md](docs/TWO-BRAINS.md); trade-offs: [docs/comparison.md](docs/comparison.md)).
- **Explicitly not planned** — an Obsidian plugin, graph view, or bidirectional-edit subsystem — the vault is plain markdown and already opens anywhere.

No dates. Ships when it ships.

## Docs

- [Why](docs/why.md) — the thesis: what is broken about agent memory and why this shape fixes it.
- [Savant cognition as memory architecture](docs/savant-cognition.md) — the longer origin story. How a personal interest in typed, pattern-indexed, never-degrading memory became the shape of this project, grounded in a survey of 60+ existing agent-memory tools.
- [Architecture](docs/architecture.md) — how the engine actually works. Storage, frontmatter schema, retrieval flow, pathways, MCP surface.
- [Comparison](docs/comparison.md) — honest look at `all41n14lla` vs. Basic Memory, MemPalace, mem0, and the MCP reference server.
- [Origin](ORIGIN.md) — where the name comes from.
- [Quickstart — Claude Desktop](docs/quickstart-claude-desktop.md) — five-minute install-to-working guide for Claude Desktop users.

## License

MIT. Copyright Jordan Truong.
