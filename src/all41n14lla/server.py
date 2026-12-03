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
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.retrieval import retrieve
from all41n14lla.engine.search import search as fts_search
from all41n14lla.engine.storage import (
    Storage,
    default_db_path,
    folder_for,
)
from all41n14lla.guard import RepetitionGuard
from all41n14lla.persona import persona_text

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
    treat as "no special voice, just the memory tools."
    """
    vault = _require_vault()
    return {"vault": str(vault), "persona": persona_text(vault)}


@mcp.tool()
def guard_output(chunks: list[str]) -> dict:
    """Cut repeated model output using the configured streaming repetition guard.

    Feed streamed text chunks through this to detect and stop a model loop
    before it repeats itself into a wall of near-duplicate output. Returns
    ``{text, loop_detected, match}`` — ``text`` is everything safe to keep.
    """
    if not _guard_enabled:
        return {"text": "".join(chunks), "loop_detected": False, "match": None}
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

    Returns ``{id, type, path}``.
    """
    vault = _require_vault()
    nt = _resolve_node_type(type)
    if nt is None:
        raise ValueError("'type' is required — one of concept, pattern, episode, constraint")

    node = MemoryNode(
        type=nt,
        content=content,
        tags=list(tags or []),
        links=list(links or []),
        answers=[a.strip() for a in (answers or []) if a and a.strip()],
    )
    file_path = vault / folder_for(nt) / f"{node.id}.md"
    node.write(file_path)
    with Storage(default_db_path(vault)) as storage:
        storage.upsert_node(node)
        if nt is NodeType.EPISODE and node.links:
            storage.increment_edges(list(node.links))
    return {"id": node.id, "type": nt.value, "path": str(file_path)}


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

    Constraints whose tags overlap the query are ALWAYS returned — a separate,
    uncapped code path exempt from the limit (deterministic context injection,
    not a ranking). Floor items carry ``floor: true`` and occupy the top slots.

    Args:
        query: The phrase to search for.
        type: Optional. Restrict to one of concept, pattern, episode, constraint.
            Restricting to a non-constraint type skips the floor (explicit scope).
        limit: Maximum number of lexical matches to return (default 10).
            Floor constraints are returned in addition to this limit.
        verify: Optional (default False). When True, each non-floor hit is
            relevance-judged and irrelevant hits are dropped; every returned
            dict gains a ``verified`` flag. Backend: a local ollama model
            (default) or TypeSafe Jev (``ALL41N14LLA_VERIFY_BACKEND=typesafe``),
            which also adds a per-hit ``relevance`` probability. If the judge
            fails for any reason the unfiltered hits are returned with
            ``verified: false`` and a one-line ``verify_reason`` —
            verification never breaks recall.

    Returns a list of ``{id, type, content, tags, links, path, score, floor}``
    dicts — floor constraints first, then rescored matches, best-first.
    """
    vault = _require_vault()
    nt = _resolve_node_type(type)
    with Storage(default_db_path(vault)) as storage:
        outcome = retrieve(storage, query, node_type=nt, limit=limit)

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
    ``<vault>/.all41n14lla/erasures/`` (id, type, and a hash of the content,
    never the content itself) and the vault is re-scanned to confirm the node
    is gone. Accepts a full UUID or an unambiguous prefix (first 8+ characters).

    Returns ``{deleted: bool, id: str | null, reason: str | null,
    receipt: str | null, remaining_after_rescan: int | null}``. If the prefix
    matches multiple nodes, nothing is deleted and ``reason`` explains. If the
    file was already gone from disk, only the index row is removed: there is
    no content left to vouch for, so ``receipt`` is null and ``reason`` says so.
    """
    from all41n14lla.erase import erase

    def _no(reason: str) -> dict:
        return {"deleted": False, "id": None, "reason": reason,
                "receipt": None, "remaining_after_rescan": None}

    vault = _require_vault()
    ident = (id or "").strip()
    if len(ident) < 8:
        # Audit sweep 2026-08-04: a blank/short id + LIKE '%' would match EVERY
        # node — enforce the docstring's own "first 8+ characters" contract.
        return _no("id must be at least the first 8 characters of the node id")
    like = ident.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with Storage(default_db_path(vault)) as storage:
        rows = storage.conn.execute(
            "SELECT id, path FROM nodes WHERE id LIKE ? ESCAPE '\\'", (f"{like}%",)
        ).fetchall()
        if not rows:
            return _no(f"no node matches '{id}'")
        if len(rows) > 1:
            return _no(f"ambiguous — '{id}' matches {len(rows)} nodes; use the full id")
        target_id = rows[0]["id"]
        target_path = Path(rows[0]["path"])
    node = None
    if target_path.exists():
        try:
            node = MemoryNode.from_file(target_path)
        except Exception:  # noqa: BLE001 — an unreadable file must not turn a forget into a silent delete
            return _no(f"{target_path.name} could not be read as a memory node; nothing deleted")
        if node.id != target_id:
            return _no(f"{target_path.name} no longer holds node {target_id}; nothing deleted")
    if node is None:
        with Storage(default_db_path(vault)) as storage:
            storage.delete_node(target_id)
        return {"deleted": True, "id": target_id,
                "reason": "file was already gone; index row removed, no receipt written",
                "receipt": None, "remaining_after_rescan": None}
    receipt = erase(vault, [node], source=None)
    return {"deleted": True, "id": target_id, "reason": None,
            "receipt": receipt.path, "remaining_after_rescan": receipt.remaining_after_rescan}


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
        rows = storage.conn.execute(
            "SELECT id, path FROM nodes WHERE id LIKE ?", (f"{query_or_id}%",)
        ).fetchall()

        node: MemoryNode | None = None
        if len(rows) == 1:
            target_path = Path(rows[0]["path"])
            if not target_path.exists():
                return {"node": None, "neighbors": [], "error": "index row orphaned"}
            node = MemoryNode.from_file(target_path)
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
