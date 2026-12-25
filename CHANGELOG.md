# Changelog

All notable changes to `all41n14lla` will be documented in this file.

## 0.3.0 — 2026-12-24

Before you update: close every client of the vault, then update all of them. Clients that share a vault need SQLite 3.42 or later in their Python; with an older one, delete `index.db` and run `reconcile` (the edge weights are lost).

- Server rules could crowd out your own rules. New server notes carry an MCP source. Your own rules come first, then those from devoured files, then the agent's. Recall shows the source, creation time and how many rules missed the cut. A stop word in the question, such as "the", no longer brings up a rule of the agent. The "don" of "don't" and everyday words such as "use" or "need" count as stop words too, in any form ("uses", "needed"), and a rule of the agent with more than four tag words needs two words of the question. Of your own rules that match by their words and missed the limit, the best three are now added at the end, so notes of an agent cannot crowd them out. How often an agent writes a word no longer changes the order of your rules. Existing notes stay as written.
- The index now holds who each memory is from (a new column, `source`). An index from 0.2.3 or earlier gets it when it is first opened, from the files. A note that an older version puts in the index afterwards does not count as yours until its file is read again, at the next start. An upgrade that is stopped half way starts again. Recall ranks the rules in the index and reads only the files of those it returns, so thousands of rules from an agent no longer slow every answer. Of a question over 5,000 characters it reads the first 5,000, because a huge one could hold up the server for a minute.
- Tags from an agent are cleaned word by word. Common words such as "the" go, short tags such as "s3" and "db" stay, in any script. A tag over 40 characters, or past 16 words for the note, is dropped. `remember` now answers with the tags it saved and the ones it dropped.
- Devour could hide the end of a note and use its title or file name as tags for a rule. The table and each prompt now show the full text, without characters a terminal would hide or reorder. What you see is what gets written.
- Zero-width spaces, soft hyphens, fillers and every other character of Unicode that takes no room are removed too, because a model reads them and you do not see them. One stays where writing needs it: a joiner inside a word of a script that uses it (Persian, Hindi), also next to a Latin word or a digit there, a joiner between two pictures, and the mark that shows a sign as a picture or as text. The flags of England, Scotland and Wales become a plain black flag, because their letters are hidden ones. The name of a file goes into its notes as it was shown to you, so `forget --source` takes that name. It also takes the shown name for a note from an older version that has a hidden character in its source.
- Devour skips links and says so. A folder that is itself a link is read when you name it. Links inside it are not. Devour writes nothing if a memory folder leads out of the vault.
- Long link lists could fill the index with pairs. The CLI and server keep the first 32 links of up to 200 characters. Devour has the same limit on pairs. Deleting a note clears its edges. Only ids that have a note get an edge now, because any other text in `links` stayed in the index after a forget. `reconcile` removes such edges.
- An agent could forget your rules. The MCP `forget` now refuses every constraint the agent did not save itself, and every note that shares its id with one. It gives the command you can run. On the command line you can still forget them. A rule an agent saved with 0.2.3 or earlier has no mark of who wrote it, so it counts as yours. That also holds for a server of an older version that still runs next to the new one, so update every client.
- Forget could leave copies and searchable text behind. It now removes matching copies across the vault, clears SQLite data on deletion, uses secure FTS deletion where available, optimizes the index and truncates the write log.
- `forget` deletes every note with the id, also one you did not name. The question now names each of them, by id and with `--source`, one line per note. With `--yes` there is no question, so it stops when one of them is a rule of yours that you did not name. When a note comes while the question is open and would go too, nothing is deleted and it is named.
- `forget --source` also names a link with one of those ids before the delete. Only its index entry goes. The linked file stays, unless it is itself one of the notes that go.
- Outside tables, the command line no longer breaks a long path over two lines, so it can be copied.
- Forget writes a receipt even when it cannot finish. If a copy is left, or another program holds the index so old text may still be in it, the receipt, the CLI and the server say "not finished", why, and what to do. The receipt has two new fields, `index_scrubbed` and `scrub_problem`. This holds for a damaged index too. When the index cannot be changed at all, nothing is deleted.
- A receipt now has the path of every deleted file. Files and folders that cannot be read are named in `unread` and make the erasure unfinished, because they may hold a copy. A broken note that still has the forgotten id in its `id:` field, or the erased `source`, is a copy that is left, and `remaining` names it. One whose front matter cannot be read goes in `unread` when the id or the start of the source stands anywhere else in it, or an escape that could spell it. What an editor left of a note (`x.md~`, `#x.md#`, `x.md.bak`, `x.MD`, Vim's `.x.md.swp`) counts too, and so does a copy in UTF-16 or UTF-32. When the id or the source has letters outside ASCII, a file in an older encoding goes in `unread`, because such letters are lost in it, and so does one with zero bytes in which no copy was found, because its letters may have been read as others. A page that only mentions the id does not.
- Forget checks first that a receipt can be written and that the index can be used. If not, it deletes nothing and says why.
- A whole UUID now always finds its note. Before, `forget` called it ambiguous when a longer id started with it. A shorter id that starts several ids is still refused, because a file can take the first 8 characters of another note as its id. `forget --exact` is for a short id of your own that starts another one.
- The command `forget` gives for your rule is only shown for a plain id (letters, digits and `. _ : @ + -`), so it is safe to paste in any shell. Otherwise it names the file to delete by hand.
- A note whose id, source, tag, link or answer holds half a character (JSON front matter can spell one) stopped `reconcile`, and could stop a forget before its receipt. Such a file is no note now.
- A few values in a note could stop everything. `decay: .nan` stopped `reconcile`. A `created` in the year 1, which Go and .NET write for "none", stopped every recall that found the note. A number too long to write out stopped a forget after the delete and before its receipt. None of them does now.
- On Windows, `forget --source` could delete and then fail to write its receipt, because the source became part of the file name. The name now has only letters, digits and `. _ -`.
- Forget deletes the files first and the index entries after, so a watcher cannot bring a note back in between. An entry that is back all the same counts as left.
- Receipts and index files are never written through a link that leads out of the vault. Forget and every command that opens the index refuse, with the reason. If you keep `.all41n14lla` elsewhere through a link, move it back into the vault.
- `reconcile` now finishes such an erasure. It clears deleted text out of the index files and says whether that worked. It exits 1 and says why when it cannot, for example when another program still holds the index. When it works, it writes a follow-up record that names the receipts it settles. Old receipts are never changed. Text deleted by 0.2.3 or earlier can still be in unused parts of `index.db`.
- A note that is a link could not be forgotten. Forget by id now removes it from the index, on the CLI and the server. A linked file outside the vault is not read or deleted. The answer and the receipt say it was left in place, or that the link leads to no file, and where the link is. A file inside the vault that holds the same note is deleted, as any copy is. The question and the answer name it. `forget --source` cannot check a linked note, because the source is in that file. It lists those ids instead.
- Long lines could stall the output guard and document import. Both now scan ahead once. The guard rejects input over 1 MB and limits its own work. The slowest 1 MB found in testing took about two seconds on a laptop, most text far less. In one long reply it compares letters with all recent lines for about the first 20 KB. After that it compares letters with the last 8 lines and whole words with older ones, so a loop such as "Retrying request 4821" and "4822" is still cut. The result says so in a new field, `weaker_check`. The window (`--repetition-window-chars`) is at most 2000 characters, and one comparison that takes too long is stopped.
- Changing a note id could break indexing. The new id now replaces the old row. A bad note no longer stops the watcher.
- One broken note could stop `recall` and `reconcile`. Recall now skips it. `reconcile` keeps the index entry of a note that broke, names the file and exits 1. A broken file that never was a note is passed over.
- A pipe or a very large file with the name of a note could hang the server or fill its memory. Vault files now go through one reader: regular files only, at most 5 MB, with at most 64 KB of front matter, no YAML aliases and at most 20 levels of nesting. A note over these limits is not saved.
- `recall` over MCP returns at most 50 matches besides the rules. With `verify`, all matches together get 10 seconds. After that they come back unfiltered, with the reason.
- Text in a note could change the owner's terminal or crash a command. The CLI now shows notes, file names and arguments as they are, without control characters and without reading `[...]` as style.
- An agent could make devour skip a file by writing its hash into a note. The hash now counts only in the front matter field `source_hash`.
- A bad index path could point reads or deletes outside the vault. Memory reads, writes and deletes now check paths first. The check asks the disk, so a vault path typed in other letter case works where the disk ignores case.
- Notes that are links are not read. `doctor` and `reconcile` now count them, and their index rows stay until the file is gone. A linked note that cannot be read does not stop work on the others. `reconcile` keeps the index entries of a note or a note folder it cannot read, names it and exits 1. Before, those entries and their edge weights could be lost. Forget refuses such a note instead of calling it gone. A `PERSONA.md` that links out of the vault is refused, with the reason.
- Reading no longer waits for another program that is writing to the index, except when an index from 0.2.3 or earlier is opened for the first time.
- Recall and forget do more checks and are slower: with 5,000 notes a recall took 31 to 33 ms before and 73 to 80 ms now, a forget 0.6 s and 3.3 s.
- Wire could lose edits or replace an older backup. It now checks for changes before swapping in a temporary file and keeps separate backups. A config that is a link stays a link, and a config keeps its file mode.
- A manual run could publish an untested or mismatched release. Only matching version tags can proceed. Tests run before the build. Only the separate publish job can request a release token.

## 0.2.3 — 2026-12-03

### Added
- Second view: a memory can carry `answers`, two to four questions it answers, phrased the way someone would ask later. They live in the file's frontmatter and are indexed in FTS5 next to the content, so a question that shares no words with the note can still find it. `remember` takes `answers` (MCP) or repeated `--answer/-a` (CLI); `recall` and `inspect` return them. Optional: a memory saved without it behaves as before. No embeddings, no new dependency.
- An index made by 0.2.2 or earlier is migrated the first time it is opened (the full-text table is rebuilt from the markdown files).
- `benchmarks/second_view.py`: 40 memories, 80 queries; the answers and the queries were written by separate model runs that saw only the memories. Measured: paraphrased queries recall@5 0.625 to 1.000, recall@1 0.425 to 0.925; direct queries unchanged at 1.000. Small and synthetic; the script's docstring lists the limits.

## 0.2.2 — 2026-11-19

### Added
- `examples/obsidian/memory.base`: open a memory store as an Obsidian vault and see every memory in a sortable table (All memories, By type, Constraints, Stale). A view only; the package never reads it. A test checks it parses and names only keys the package writes.
- README: an "Open it in Obsidian" section.

## 0.2.1 — 2026-11-17

### Changed
- Docs, tests, benchmarks and examples: sample data refreshed. No code behaviour changes: the only `src` edits are one docstring example and one comment.
- README: an Architecture section (a code map of 0.2.0) and a status line that matches what is on PyPI.

## 0.2.0 — 2026-10-15

### Added
- `all41n14lla reincarnate` — interactive first run. Eight plain questions; answers become the
  assistant's first memories (constraints for the "never"s, concepts for the facts), the persona
  comes online from the name/address/tone, and the birth is recorded as the first episode linked
  to every skill. `--answers file.json` for a non-interactive rebirth. Nothing invented on an
  empty answer; nothing read from disk. 11 tests. `--wire` wires every MCP client after the birth.
- `all41n14lla devour <path>` — Predator. Analyzes ONE file or directory and proposes memories as
  a numbered table; writes nothing until `--accept all` / `--accept 1,3` / `-i`. Deterministic
  rules (markdown title+paragraph → concept, never/always lines → constraint, code docstring →
  concept); skips binaries, generated dirs, files > 200 KB. Every written node carries `source`
  + `source_hash`; an unchanged file is never proposed twice. The meal is recorded as an episode
  linked to what it gained. 8 tests.
- `all41n14lla evolve` — read-only tier report (Sage → Great Sage → Wisdom King Raphael by
  episodes remembered) with what each tier may do. 3 tests.
- Provenance fields `source` / `source_hash` on `MemoryNode`, round-tripped through frontmatter.
- `all41n14lla forget --source <path|prefix|glob>` — verifiable erasure. Every forget (by id or
  by source) now writes a receipt to `.all41n14lla/erasures/`: ids + content hashes, count, when,
  and a re-scan proving zero remain. 5 tests.


The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Verified recall: TypeSafe backend (2026-10-08). `ALL41N14LLA_VERIFY_BACKEND=typesafe` sends every non-floor hit of a `recall(verify=True)` to TypeSafe Jev as one Noul question each, batched into a single `POST /v1/systemone`, and keeps hits whose probability of relevance is `>= ALL41N14LLA_VERIFY_THRESHOLD` (default 0.5). Kept hits carry `relevance`. Key from `TYPESAFE_API_KEY` or the macOS login keychain. Same failure contract as the ollama judge: any failure returns the unfiltered hits with `verified: false`, now with a one-line `verify_reason`. Default backend stays `ollama`; plain `httpx`, no new dependency. Tests mock all HTTP; none touch the network.
- Type-aware retrieval: deterministic constraint floor (tag-overlap injection, exempt from the result limit, capped at 50 with an overflow flag), per-type rescoring with tag-overlap bonus, 30-day-half-life episode decay, 90-day floored pattern recency. New module: `all41n14lla.engine.retrieval`.
- `doctor` constraint-floor diagnostics: floor status, untagged (floor-invisible) constraints, tag hotspots.
- Constraint-recall benchmark (`benchmarks/constraint_recall.py`) + comparison column.
- `all41n14lla wire` — detects installed MCP clients (Claude Code, Claude Desktop, Cursor, Gemini CLI, Codex CLI) and adds the server block to each config. Idempotent, conflict-aware, backs up modified configs, `--dry-run` previews, `--force` replaces a differing JSON entry. New module: `all41n14lla.wire`.
- Python 3.14 in the CI matrix and trove classifiers.

### Fixed
- **Multi-word recall returned too few (or no) matches.** `_sanitize` first wrapped the whole query as one FTS5 phrase (adjacency-required), then quoted each term but joined them with FTS5's implicit AND (every term required in one note) — so a recall query whose words were spread across different notes (e.g. `recall "sqlite backup schedule"`) silently dropped relevant matches. A tool named `recall` is recall-oriented: terms are now quoted individually and joined with `OR`, so a note matching ANY term is a candidate and BM25 ranks notes matching more (and rarer) terms higher (the all-terms note still sorts top). Operators stay neutralized; single-term queries are unchanged. Affects both the CLI and the MCP server's `recall` tool.
- CLI honors `ALL41N14LLA_VAULT` for default vault resolution, matching the MCP server.

### Changed
- Docs no longer hard-code test counts (they drifted three ways across two files); CI is the source of truth.
- README install path is one command (`pipx install all41n14lla && all41n14lla init && all41n14lla wire`); from-source setup lives in CONTRIBUTING.md and uses version-agnostic `python3 -m venv`.

## [0.1.0] - 2026-04-25

First stable release. Drops the alpha tag — `pipx install all41n14lla` now works without the `--pre` flag.

### Fixed
- Pinned `httpx>=0.27,<1` in project dependencies. Without this pin, `pipx install --pip-args='--pre' all41n14lla` (the alpha install path) cascaded the `--pre` flag to every transitive dependency and pulled `httpx 1.0.dev3`, which removed `httpx.TransportError` from its top-level namespace and crashed `mcp` import via `httpx_sse`. Stable installs from `0.1.0` onward don't need `--pre`, but the pin also defends future alpha installs against the same trap.

### Changed
- Project graduates from alpha to stable. No API or behavior changes versus `0.1.0a2` other than the dependency pin above.

## [0.1.0a2] - 2026-04-24

Integrity-fix alpha. Closes the watchdog + pathways gaps from `0.1.0a1` so the docs match the implementation exactly.

### Added
- Watchdog observer runs inside `serve` — hand-edits to vault markdown files sync into the index live. New module: `all41n14lla.watcher`.
- `remember episode ... --links a,b,c` increments pathways edge weights for each co-occurring id pair. New method: `Storage.increment_edges`.
- `inspect <query_or_id>` CLI command wired to the engine (accepts either a node id prefix or a search phrase, renders node + top-10 edge neighbors).
- `keywords` field in `pyproject.toml` for PyPI search discoverability; additional classifiers (`Intended Audience`, `Topic`, `Operating System`).
- GitHub Actions CI: test matrix on Python 3.11 / 3.12 / 3.13 (Ubuntu), plus `ruff check` (soft fail for now). Trusted-publishing workflow for PyPI on tag push.
- CI + PyPI + Python + License badges in README.
- `CONTRIBUTING.md`, `.github/ISSUE_TEMPLATE/bug_report.yml`, `.github/ISSUE_TEMPLATE/feature_request.yml`, `.github/pull_request_template.md`.
- Tests: `test_pathways.py` (4 tests), `test_watcher.py` (6 tests). Suite now runs 26 tests.

### Changed
- `Storage` imports `datetime` / `timezone` to stamp edge rows.
- Documentation claims about live watchdog reconciliation and pathways auto-increment now match reality; no soft-walk needed.

### Fixed
- n/a (this release closes documented gaps rather than fixing regressions).

## [0.1.0a1] - 2026-04-24

First public alpha. Shipped to PyPI and GitHub Releases.

### Added
- Four node types: `concept`, `pattern`, `episode`, `constraint`. Each stored as a markdown file with YAML frontmatter in its own folder (`concepts/`, `patterns/`, `episodes/`, `constraints/`).
- SQLite index with FTS5 virtual table over content + tags (Porter tokenizer, BM25 ranking).
- Edges table for co-occurrence pathways (table only — auto-increment ships in 0.1.0a2).
- MCP stdio server exposing five tools: `remember`, `recall`, `forget`, `inspect`, `consolidate`.
- CLI entry point `all41n14lla` with commands `init`, `serve`, `doctor`, `remember`, `recall`, `forget`, `reconcile`, `version`. `inspect` and `consolidate` are stubs in this release.
- Default vault path `~/.all41n14lla/` (hidden dotfile); configurable via `--path` on `init` or `ALL41N14LLA_VAULT` env var on `serve`.
- Documentation: README, `docs/why.md`, `docs/architecture.md`, `docs/comparison.md`, `docs/savant-cognition.md`, `ORIGIN.md`.
- 16 automated tests covering nodes, CLI, storage lifecycle, search, and MCP server smoke paths.

### Known issues
- `watchdog` library is a dependency but the live observer is not wired into `serve` yet (ships in `0.1.0a2`). Use `all41n14lla reconcile` after hand-editing files until then.
- Pathways edges table exists but writes are not yet auto-incremented on `remember` calls. `consolidate` is stubbed.
- No embeddings — retrieval is lexical only. Semantic recall lands in `v0.2`.
- Tested on Python 3.13.13 on macOS arm64; other platforms via CI matrix as of `0.1.0a2`.

[Unreleased]: https://github.com/bludragon-ai/all41n14lla/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/bludragon-ai/all41n14lla/releases/tag/v0.1.0
[0.1.0a2]: https://github.com/bludragon-ai/all41n14lla/releases/tag/v0.1.0a2
[0.1.0a1]: https://github.com/bludragon-ai/all41n14lla/releases/tag/v0.1.0a1
