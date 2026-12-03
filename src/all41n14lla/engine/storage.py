"""SQLite index for all41n14lla.

Markdown files on disk are the canonical source of truth. This module maintains a
SQLite database at ``<vault>/.all41n14lla/index.db`` that mirrors the on-disk state
for fast lookup and full-text search.

Schema
------
``nodes``      one row per memory file (id, type, path, timestamps, stale, decay)
``nodes_fts``  FTS5 virtual table on ``content``, ``tags`` and ``answers``, Porter tokenizer
``edges``      co-occurrence edges between concept ids (for pathways)

Thread-safety
-------------
Intended for single-process use. The connection is opened with WAL mode so readers
never block writers. The class is a context manager; open it, do work, close it.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

logger = logging.getLogger(__name__)

from all41n14lla.engine.nodes import MemoryNode, NodeType

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id       TEXT PRIMARY KEY,
    type     TEXT NOT NULL,
    path     TEXT NOT NULL UNIQUE,
    created  TEXT NOT NULL,
    updated  TEXT NOT NULL,
    stale    INTEGER NOT NULL DEFAULT 0,
    decay    REAL NOT NULL DEFAULT 0.0
);

CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
    id UNINDEXED,
    content,
    tags,
    answers,
    tokenize='porter'
);

CREATE TABLE IF NOT EXISTS edges (
    src_id  TEXT NOT NULL,
    dst_id  TEXT NOT NULL,
    weight  REAL NOT NULL DEFAULT 1.0,
    updated TEXT NOT NULL,
    PRIMARY KEY (src_id, dst_id)
);

CREATE INDEX IF NOT EXISTS idx_nodes_type  ON nodes(type);
CREATE INDEX IF NOT EXISTS idx_nodes_stale ON nodes(stale);
"""


def _fts_needs_answers_column(conn: sqlite3.Connection) -> bool:
    """True when ``nodes_fts`` exists from before the ``answers`` column (an index from 0.2.2 or earlier)."""
    cols = [row[1] for row in conn.execute("PRAGMA table_info(nodes_fts)").fetchall()]
    return bool(cols) and "answers" not in cols


NODE_FOLDERS = ("concepts", "patterns", "episodes", "constraints")


def folder_for(node_type: NodeType) -> str:
    """Return the plural folder name for a NodeType."""
    return f"{node_type.value}s"


class Storage:
    """Context-managed wrapper around the SQLite index."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._conn: sqlite3.Connection | None = None

    def __enter__(self) -> Self:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        rebuild_fts = _fts_needs_answers_column(conn)
        if rebuild_fts:
            conn.execute("DROP TABLE nodes_fts")
        conn.executescript(SCHEMA)
        self._conn = conn
        if rebuild_fts:
            self._refill_fts()
        return self

    def __exit__(self, *exc) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Storage is not open — use as a context manager")
        return self._conn

    def _refill_fts(self) -> None:
        """Rebuild the full-text rows from the markdown files (the source of truth).

        Runs once, when an index made before the ``answers`` column is opened. A row whose
        file is gone or unreadable is skipped; ``reconcile`` drops it later.
        """
        for row in self.conn.execute("SELECT id, path FROM nodes").fetchall():
            try:
                node = MemoryNode.from_file(Path(row["path"]))
            except (OSError, KeyError, ValueError, TypeError) as exc:
                logger.debug("fts refill: skipping %s: %s", row["path"], exc)
                continue
            self.conn.execute(
                "INSERT INTO nodes_fts (id, content, tags, answers) VALUES (?, ?, ?, ?)",
                (row["id"], node.content, " ".join(node.tags), "\n".join(node.answers)),
            )
        self.conn.commit()

    def upsert_node(self, node: MemoryNode) -> None:
        if node.path is None:
            raise ValueError("Node must be written to disk (node.path set) before indexing")
        self.conn.execute(
            """
            INSERT INTO nodes (id, type, path, created, updated, stale, decay)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                type    = excluded.type,
                path    = excluded.path,
                updated = excluded.updated,
                stale   = excluded.stale,
                decay   = excluded.decay
            """,
            (
                node.id,
                node.type.value,
                str(node.path),
                node.created.isoformat(),
                node.updated.isoformat(),
                int(node.stale),
                node.decay,
            ),
        )
        self.conn.execute("DELETE FROM nodes_fts WHERE id = ?", (node.id,))
        self.conn.execute(
            "INSERT INTO nodes_fts (id, content, tags, answers) VALUES (?, ?, ?, ?)",
            (node.id, node.content, " ".join(node.tags), "\n".join(node.answers)),
        )
        self.conn.commit()

    def delete_node(self, node_id: str) -> bool:
        cur = self.conn.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
        self.conn.execute("DELETE FROM nodes_fts WHERE id = ?", (node_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def get_node_row(self, node_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()

    def list_nodes(self, node_type: NodeType | None = None) -> list[sqlite3.Row]:
        if node_type is not None:
            sql = "SELECT * FROM nodes WHERE type = ? ORDER BY updated DESC"
            return self.conn.execute(sql, (node_type.value,)).fetchall()
        return self.conn.execute(
            "SELECT * FROM nodes ORDER BY updated DESC"
        ).fetchall()

    def reconcile(self, vault_path: Path) -> tuple[int, int]:
        """Scan vault folders, reindex every valid file, drop rows whose files vanished.

        Returns ``(indexed, removed)``.
        """
        vault_path = Path(vault_path)
        seen: set[str] = set()
        indexed = 0
        for folder in NODE_FOLDERS:
            folder_path = vault_path / folder
            if not folder_path.exists():
                continue
            for md_file in folder_path.glob("*.md"):
                try:
                    node = MemoryNode.from_file(md_file)
                except (OSError, KeyError, ValueError, TypeError) as exc:
                    logger.debug("skipping unparsable memory %s: %s", md_file, exc)
                    continue
                self.upsert_node(node)
                seen.add(node.id)
                indexed += 1
        existing = {
            row["id"]
            for row in self.conn.execute("SELECT id FROM nodes").fetchall()
        }
        stale_ids = existing - seen
        for sid in stale_ids:
            self.delete_node(sid)
        return indexed, len(stale_ids)

    def increment_edges(self, node_ids: list[str]) -> int:
        """Increment pairwise edge weights for a list of co-occurring node ids.

        Pairs are stored in canonical order (smaller id first) so that a given
        pair of ids always maps to a single row. Called by ``remember episode``
        when the episode's ``links`` field names related nodes — the edges
        table accumulates the co-occurrence signal the ``consolidate`` pass
        will promote into patterns in v0.2.

        Returns the number of pair updates written.
        """
        unique_ids = list(dict.fromkeys(node_ids))
        if len(unique_ids) < 2:
            return 0
        now = datetime.now(UTC).isoformat()
        pairs = [
            (min(a, b), max(a, b))
            for i, a in enumerate(unique_ids)
            for b in unique_ids[i + 1:]
        ]
        for src, dst in pairs:
            self.conn.execute(
                """
                INSERT INTO edges (src_id, dst_id, weight, updated)
                VALUES (?, ?, 1.0, ?)
                ON CONFLICT(src_id, dst_id) DO UPDATE SET
                    weight = weight + 1.0,
                    updated = excluded.updated
                """,
                (src, dst, now),
            )
        self.conn.commit()
        return len(pairs)


def default_db_path(vault_path: Path) -> Path:
    """Canonical index location for a given vault."""
    return Path(vault_path) / ".all41n14lla" / "index.db"
