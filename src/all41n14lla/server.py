"""all41n14lla MCP server (stdio transport).

Exposes ``remember``, ``recall``, ``forget``, ``inspect``, and ``consolidate``
as MCP tools for any MCP-capable client (Claude Desktop, Claude Code, Cursor,
etc.).

Vault location
--------------
The environment variable ``ALL41N14LLA_VAULT``, if set, points at the vault
root. Otherwise the server falls back to ``~/.all41n14lla/`` (the hidden
dotfile created by ``all41n14lla init``).
"""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.retrieval import STOP_WORDS, retrieve
from all41n14lla.engine.search import search as fts_search
from all41n14lla.engine.storage import (
    Storage,
    capped_links,
    default_db_path,
    folder_for,
    index_link_out,
    inside_vault,
    is_linked_note,
    out_of_reach,
)
from all41n14lla.guard import RepetitionGuard
from all41n14lla.persona import persona_refused, persona_text

mcp = FastMCP(
    "all41n14lla",
    instructions=(
        "If the vault has a persona (call identity first to check), follow it. "
        "Recall relevant memory before answering, remember durable user facts, "
        "preferences, decisions, events, and rules, and use guard_output on "
        "streamed model text when repetition protection is enabled."
    ),
)

_guard_enabled = True
_guard_threshold = 0.82
_guard_window_chars = 150


def _vault_path() -> Path:
    env = os.environ.get("ALL41N14LLA_VAULT")
    base = Path(env) if env else Path.home() / ".all41n14lla"
    return base.expanduser().resolve()


def _require_vault() -> Path:
    vault = _vault_path()
    if not vault.exists():
        raise RuntimeError(
            f"No vault at {vault}. Run `all41n14lla init` first, "
            "or set ALL41N14LLA_VAULT to an existing vault path."
        )
    return vault


@mcp.tool()
def identity() -> dict:
    """Return this vault's persona, if one has been set. Call at session start.

    A vault works with no persona at all — this returns
    ``{"vault": str, "persona": None}`` in that case, which the client should
    treat as "no special voice, just the memory tools." A persona file that was
    refused adds ``reason``; tell the user.
    """
    vault = _require_vault()
    refused = persona_refused(vault)
    return {"vault": str(vault), "persona": persona_text(vault), **({"reason": refused} if refused else {})}


@mcp.tool()
def guard_output(chunks: list[str]) -> dict:
    """Cut repeated model output using the configured streaming repetition guard.

    Feed streamed text chunks through this to detect and stop a model loop
    before it repeats itself into a wall of near-duplicate output. Returns
    ``{text, loop_detected, match, weaker_check}`` — ``text`` is everything safe
    to keep. ``weaker_check: true`` means the text was too long to check in full:
    past the first part, a line was compared by letters with the last few lines
    and by whole words with older ones.
    """
    size = 0
    for chunk in chunks:
        size += len(chunk.encode("utf-8"))
        if size > 1024 * 1024:
            raise ValueError("guard_output input exceeds 1 MB")
    if not _guard_enabled:
        return {"text": "".join(chunks), "loop_detected": False, "match": None, "weaker_check": False}
    guard = RepetitionGuard(threshold=_guard_threshold, window_chars=_guard_window_chars)
    list(guard.feed(chunks))
    return guard.result()


def _resolve_node_type(name: str | None) -> NodeType | None:
    if not name:
        return None
    try:
        return NodeType(name.lower())
    except ValueError as exc:
        raise ValueError(
            f"Unknown type '{name}'. Must be one of: "
            "concept, pattern, episode, constraint."
        ) from exc


_TAG_WORD = re.compile(r"[^\W_]+")
_TAG_WORD_AND_GAP = re.compile(r"([^\W_]+)[\W_]*")
MAX_TAG_CHARS = 40
MAX_TAG_WORDS = 16
MAX_RECALL = 50


def _mcp_tags(tags: list[str]) -> tuple[list[str], list[str]]:
    """Split an agent's tags into the ones to save and the ones to drop.

    One tag may hold several words, and each of them can pull a rule into recall. So stop
    words go one by one, and the limit counts words, not tags.
    """
    kept: list[str] = []
    dropped: list[str] = []
    room = MAX_TAG_WORDS
    for tag in tags:
        clean = _TAG_WORD_AND_GAP.sub(lambda m: "" if m[1].lower() in STOP_WORDS else m[0], tag)
        clean = clean.strip() if clean == tag else clean.strip(" \t\r\n-_/.,:")
        words = len(_TAG_WORD.findall(clean))
        if 0 < words <= room and len(clean) <= MAX_TAG_CHARS:
            kept.append(clean)
            room -= words
        else:
            dropped.append(tag if len(tag) <= MAX_TAG_CHARS else tag[:MAX_TAG_CHARS] + "...")
    return kept, dropped


@mcp.tool()
def remember(
    type: str,
    content: str,
    tags: list[str] | None = None,
    links: list[str] | None = None,
    answers: list[str] | None = None,
) -> dict:
    """Save a memory for future recall.

    Use this whenever the user shares a fact, decision, playbook, observation,
    or rule that should persist across sessions. Memories are written to
    markdown files on the user's disk; the user can edit them by hand later
    and the index reconciles on next read.

    The ``type`` argument is required and determines retrieval behavior:

    - ``concept``: a stable idea or definition ("CQRS separates reads and writes")
    - ``pattern``: a repeated behavior or playbook ("run pytest before every commit")
    - ``episode``: a specific event that happened ("shipped v0.3 to staging on Tuesday")
    - ``constraint``: a hard rule the agent should always respect ("never commit secrets")

    ``answers`` is optional and worth filling: two to four short questions this
    memory answers, phrased the way someone would ask later and in different
    words from ``content`` ("when is the car due for service?" for a note about
    an oil change). They are indexed for recall, so a question that shares no
    words with the note can still find it.

    ``links`` are ids of related notes: the first 32, each at most 200 characters.
    An episode connects the ones that exist.

    A note over 5 MB, or with more than 64 KB of tags, links and answers, is not saved.

    ``tags`` are saved without common words such as "the" or "to". A tag over 40
    characters, or one that takes the note past 16 words, is not saved. Give a
    constraint at most four tag words: with more, two of them must be in the
    question before it bypasses the limit of ``recall``.

    Returns ``{id, type, path, tags, dropped_tags}``: the tags as saved, and the
    ones that were not. If a tag that matters was dropped, tell the user.
    """
    vault = _require_vault()
    nt = _resolve_node_type(type)
    if nt is None:
        raise ValueError("'type' is required — one of concept, pattern, episode, constraint")

    kept_tags, dropped_tags = _mcp_tags(tags or [])
    node = MemoryNode(
        type=nt,
        content=content,
        tags=kept_tags,
        source="mcp",
        links=capped_links(links or []),
        answers=[a.strip() for a in (answers or []) if a and a.strip()],
    )
    file_path = vault / folder_for(nt) / f"{node.id}.md"
    if not inside_vault(vault, file_path):
        raise ValueError("Unsafe path outside vault")
    with Storage(default_db_path(vault)) as storage:
        node.write(file_path)
        storage.upsert_node(node)
        if nt is NodeType.EPISODE and node.links:
            storage.increment_edges(list(node.links))
    return {"id": node.id, "type": nt.value, "path": str(file_path),
            "tags": kept_tags, "dropped_tags": dropped_tags}


@mcp.tool()
def recall(
    query: str,
    type: str | None = None,
    limit: int = 10,
    verify: bool = False,
) -> list[dict]:
    """Search stored memories with type-aware, deterministic retrieval.

    Use this whenever you need to look up what the user previously remembered
    before answering. Lexical matches rank by BM25 with per-type policies:
    concepts gain a tag-overlap bonus, patterns a moderate recency boost,
    episodes a strong 30-day-half-life decay.

    Up to 50 constraints with a matching tag bypass the lexical limit: the user's own rules
    first, then those from devoured files, then those saved with ``remember``, which need two
    matching words when they have more than four tag words. Up to three of
    the user's own rules that match by their words and missed the limit come last. Each hit includes
    source, created and, if any rules were cut, their count in floor_overflow. Floor items carry ``floor: true`` and occupy the top slots.

    Args:
        query: The phrase to search for. Only its first 5,000 characters count.
        type: Optional. Restrict to one of concept, pattern, episode, constraint.
            Restricting to a non-constraint type skips the floor (explicit scope).
        limit: Maximum number of lexical matches to return (default 10). From 1 to 50;
            a number outside of that counts as the nearest one.
            Floor constraints are returned in addition to this limit.
        verify: Optional (default False). When True, each non-floor hit is
            relevance-judged and irrelevant hits are dropped; every returned
            dict gains a ``verified`` flag. Backend: a local ollama model
            (default) or TypeSafe Jev (``ALL41N14LLA_VERIFY_BACKEND=typesafe``),
            which also adds a per-hit ``relevance`` probability. If the judge
            fails for any reason, or needs more than 10 seconds for all hits
            together, the unfiltered hits are returned with
            ``verified: false`` and a one-line ``verify_reason`` —
            verification never breaks recall.

    Returns a list of ``{id, type, content, tags, links, path, score, floor}``
    dicts — floor constraints first, then rescored matches, best-first.
    """
    vault = _require_vault()
    nt = _resolve_node_type(type)
    with Storage(default_db_path(vault)) as storage:
        outcome = retrieve(storage, query, node_type=nt, limit=min(max(limit, 1), MAX_RECALL))

    hits = [
        {
            "id": node.id,
            "type": node.type.value,
            "content": node.content,
            "tags": list(node.tags),
            "links": list(node.links),
            "answers": list(node.answers),
            "path": str(node.path) if node.path else None,
            "score": score,
            "floor": node.id in outcome.floor_ids,
            "source": node.source,
            "created": node.created.isoformat(),
            **({"floor_overflow": outcome.floor_dropped} if outcome.floor_dropped else {}),
        }
        for node, score in outcome.results
    ]

    if verify:
        from all41n14lla.engine.verify import verify as verify_recall

        result = verify_recall(query, hits)
        hits = result.hits
        for h in hits:
            h["verified"] = result.verified
            if not result.verified and result.reason:
                h["verify_reason"] = result.reason

    return hits


@mcp.tool()
def forget(id: str) -> dict:
    """Permanently delete a memory by id, and leave an erase receipt.

    Use this when the user explicitly asks to remove a specific remembered
    item. Deletes both the markdown file on disk and the index row, through the
    same path as ``all41n14lla forget``: a JSON receipt is written under
    ``<vault>/.all41n14lla/erasures/`` and the vault is re-scanned to confirm the
    node is gone. The receipt has the id, type, source and path of each deleted
    file, a hash of its content, what is left and what could not be read. It never
    has the content itself. Accepts a full id or an unambiguous prefix (first 8+
    characters).

    Returns ``{deleted: bool, id: str | null, reason: str | null,
    receipt: str | null, remaining_after_rescan: int | null,
    index_scrubbed: bool | null}``. If the prefix matches multiple nodes,
    nothing is deleted and ``reason`` explains. If the file was already gone
    from disk, only the index row is removed: there is no content left to vouch
    for, so ``receipt`` is null and ``reason`` says so. There is a receipt all the same
    when a broken copy is left or something in the vault cannot be read.

    ``deleted: false`` with a ``receipt`` means the erasure started but is not
    finished: a copy is left, a file or folder of the vault cannot be read and may
    hold one, or ``index_scrubbed`` is false because the index could not be cleared,
    for example while another program reads it. Pass ``reason`` on to the user. A broken
    file counts as a copy when the id still stands in its ``id:`` field. A page that only
    mentions the id does not.

    Nothing is deleted when no receipt can be written or the index cannot be changed.

    A constraint that was not saved with ``remember`` is one of the user's own rules.
    It cannot be forgotten here, and neither can a note that shares its id. ``reason``
    has the command the user can run.

    A note that is a link loses its index rows. A linked file outside the vault is
    left in place, or was already gone; ``reason`` and the receipt say which and
    name the link. Tell the user, because that file can still hold the text. A file
    inside the vault that holds the same note is deleted, and ``reason`` names it.
    """
    from all41n14lla.erase import (
        deleted_too,
        erase_ids,
        exactly,
        index_unusable,
        look_for,
        not_scrubbed,
        owners_rule,
    )

    def _no(reason: str) -> dict:
        return {"deleted": False, "id": None, "reason": reason,
                "receipt": None, "remaining_after_rescan": None, "index_scrubbed": None}

    vault = _require_vault()
    ident = (id or "").strip()
    if len(ident) < 8:
        # Audit sweep 2026-08-04: a blank/short id + LIKE '%' would match EVERY
        # node — enforce the docstring's own "first 8+ characters" contract.
        return _no("id must be at least the first 8 characters of the node id")
    refused = index_link_out(default_db_path(vault))
    if refused:
        return _no(f"{refused} Nothing was deleted.")
    try:
        with Storage(default_db_path(vault)) as storage:
            rows = storage.find_rows(ident)
    except sqlite3.Error as exc:
        return _no(index_unusable(exc))
    if not rows:
        return _no(f"no node matches '{id}'")
    if len(rows) > 1:
        command = exactly(vault, ident) if any(row["id"] == ident for row in rows) else None
        only = f". Only the user can delete the one with exactly this id, with this command: {command}" if command else ""
        return _no(f"ambiguous — '{id}' matches {len(rows)} nodes; use the full id{only}")
    target_id = rows[0]["id"]
    target_path = Path(rows[0]["path"])
    linked = is_linked_note(vault, target_path)
    if not linked and out_of_reach(vault, target_path):
        return _no(f"{target_path.name} cannot be read. Nothing was deleted.")
    if not linked and not inside_vault(vault, target_path):
        return _no("Unsafe path outside vault")
    if not linked and target_path.exists():
        try:
            node = MemoryNode.from_file(target_path)
        except (OSError, ValueError):
            return _no(f"{target_path.name} could not be read as a memory node; nothing deleted")
        if node.id != target_id:
            return _no(f"{target_path.name} no longer holds node {target_id}; nothing deleted")
    copies, unsure = look_for(vault, target_id)
    refused = owners_rule(vault, target_id, rows[0]["type"], linked, copies)
    if refused:
        return _no(refused)
    if not copies and not linked and not unsure:
        with Storage(default_db_path(vault)) as storage:
            storage.delete_node(target_id)
            unscrubbed = storage.finish_erasure()
        return {"deleted": unscrubbed is None, "id": target_id,
                "reason": "file was already gone; index row removed, no receipt written"
                          + (f". {not_scrubbed(unscrubbed)}" if unscrubbed else ""),
                "receipt": None, "remaining_after_rescan": None, "index_scrubbed": unscrubbed is None}
    try:
        receipt = erase_ids(vault, {target_id})
    except ValueError as exc:
        return _no(str(exc))
    problem = receipt.unfinished()
    too = deleted_too([node.path for node in copies if node.path]) if linked else None
    reason = " ".join(filter(None, [problem, receipt.left_in_place(), too])) or None
    return {"deleted": problem is None, "id": target_id, "reason": reason,
            "receipt": receipt.path, "remaining_after_rescan": receipt.remaining_after_rescan,
            "index_scrubbed": receipt.index_scrubbed}


@mcp.tool()
def inspect(query_or_id: str) -> dict:
    """Look up a single memory plus its nearest co-occurrence neighbors.

    If the argument matches a node id (full UUID or unambiguous prefix),
    returns that node. Otherwise runs a search and returns the top match.
    Either way, includes the 10 most-weighted edge neighbors from the pathways
    graph.

    Use this when the user wants to explore what's around a specific memory
    rather than search broadly. Returns ``{node, neighbors}`` or
    ``{node: null, neighbors: [], error: <reason>}`` on miss.
    """
    vault = _require_vault()
    with Storage(default_db_path(vault)) as storage:
        rows = storage.find_rows(query_or_id)

        node: MemoryNode | None = None
        if len(rows) == 1:
            target_path = Path(rows[0]["path"])
            if not inside_vault(vault, target_path) or not target_path.exists():
                return {"node": None, "neighbors": [], "error": "index row orphaned"}
            try:
                node = MemoryNode.from_file(target_path)
            except (OSError, ValueError):
                return {"node": None, "neighbors": [], "error": f"{target_path.name} cannot be read as a memory note"}
        else:
            hits = fts_search(storage, query_or_id, limit=1)
            if hits:
                node, _ = hits[0]

        if node is None:
            return {"node": None, "neighbors": [], "error": "no match"}

        edges = storage.conn.execute(
            """
            SELECT dst_id AS neighbor_id, weight FROM edges WHERE src_id = ?
            UNION
            SELECT src_id AS neighbor_id, weight FROM edges WHERE dst_id = ?
            ORDER BY weight DESC
            LIMIT 10
            """,
            (node.id, node.id),
        ).fetchall()

    return {
        "node": {
            "id": node.id,
            "type": node.type.value,
            "content": node.content,
            "tags": list(node.tags),
            "links": list(node.links),
            "answers": list(node.answers),
        },
        "neighbors": [
            {"id": r["neighbor_id"], "weight": float(r["weight"])} for r in edges
        ],
    }


@mcp.tool()
def consolidate() -> dict:
    """Promote high-co-occurrence concepts into patterns and apply decay.

    v0.1 scaffold only. Real implementation ships in v0.2.0. Calling this now
    returns a stub status so clients can confirm the tool is wired.
    """
    return {
        "status": "pending_v0.2.0",
        "message": "Pattern promotion and decay land in v0.2.0.",
    }


def main(
    repetition_guard: bool = True,
    repetition_threshold: float = 0.82,
    repetition_window_chars: int = 150,
) -> None:
    """Entry point for ``all41n14lla serve``.

    Starts a watchdog observer on the vault (if it exists) so hand-edits to
    markdown files land in the SQLite index live, then runs the MCP stdio
    server. Observer is stopped cleanly on shutdown.
    """
    import logging

    from all41n14lla.watcher import start_observer

    global _guard_enabled, _guard_threshold, _guard_window_chars
    _guard_enabled = repetition_guard
    _guard_threshold = repetition_threshold
    _guard_window_chars = repetition_window_chars
    logging.getLogger(__name__).info(
        "Repetition guard %s (threshold=%.3f, window_chars=%d)",
        "enabled" if repetition_guard else "disabled",
        repetition_threshold,
        repetition_window_chars,
    )

    vault = _vault_path()
    observer = start_observer(vault) if vault.exists() else None
    try:
        mcp.run()
    finally:
        if observer is not None:
            observer.stop()
            observer.join(timeout=5)


if __name__ == "__main__":
    main()
