"""SQLite index for all41n14lla.

Markdown files on disk are the canonical source of truth. This module maintains a
SQLite database at ``<vault>/.all41n14lla/index.db`` that mirrors the on-disk state
for fast lookup and full-text search.

Schema
------
``nodes``      one row per memory file (id, type, path, timestamps, stale, decay, source)
``nodes_fts``  FTS5 virtual table on ``content``, ``tags`` and ``answers``, Porter tokenizer
``edges``      co-occurrence edges between concept ids (for pathways)

Thread-safety
-------------
Intended for single-process use. The connection is opened with WAL mode so readers
never block writers. The class is a context manager; open it, do work, close it.
"""
from __future__ import annotations

import errno
import logging
import os
import sqlite3
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

logger = logging.getLogger(__name__)

from all41n14lla.engine.nodes import MemoryNode, NodeType

# The source of a row until its file was asked, and the default of the column. So a note that an older version
# writes to the index, without a word about its source, does not count as the owner's.
NOT_KNOWN = "?"

FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
    id UNINDEXED,
    content,
    tags,
    answers,
    tokenize='porter'
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id       TEXT PRIMARY KEY,
    type     TEXT NOT NULL,
    path     TEXT NOT NULL UNIQUE,
    created  TEXT NOT NULL,
    updated  TEXT NOT NULL,
    stale    INTEGER NOT NULL DEFAULT 0,
    decay    REAL NOT NULL DEFAULT 0.0,
    source   TEXT DEFAULT '?'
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
""" + FTS


def _lacks(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """True when *table* exists from before *column*: ``answers`` came with 0.2.3, ``source`` after it."""
    cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    return bool(cols) and column not in cols


NODE_FOLDERS = ("concepts", "patterns", "episodes", "constraints")


IN_USE = "another program is using them. Close it, then run `all41n14lla reconcile`."


UUID_CHARS = 36
MAX_LINKS = 32
MAX_LINK_CHARS = 200


def capped_links(links: list[str]) -> list[str]:
    """The links one note may carry. A link is a note id, so a very long string is not one."""
    return [link for link in links if len(link) <= MAX_LINK_CHARS][:MAX_LINKS]


def below_vault(vault: Path, path: Path) -> Path | None:
    """*path* relative to *vault*, or None when it is not below it.

    Asks the disk whether a parent folder IS the vault, instead of comparing spellings: on a disk
    that ignores letter case, ``~/Vault`` and ``~/vault`` are one folder.
    """
    path = path.absolute()
    for parent in path.parents:
        try:
            if parent.samefile(vault):
                return path.relative_to(parent)
        except OSError:
            continue
    return None


def _is_note_path(relative: Path) -> bool:
    return (
        len(relative.parts) == 2 and relative.parts[0] in NODE_FOLDERS and relative.suffix == ".md"
    )


def inside_vault(vault: Path, path: Path, *, indexed: bool = True) -> bool:
    """Index paths have a fixed layout. Copies may be anywhere under the vault."""
    try:
        relative = below_vault(vault, path)
        if relative is None or (indexed and not _is_note_path(relative)):
            return False
        base = path.absolute().parents[len(relative.parts) - 1]
        return (
            path.suffix == ".md" and ".." not in relative.parts
            and not path.is_symlink() and not path.parent.is_symlink()
            and path.resolve() == base.resolve() / relative
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _in_note_folder(vault: Path, path: Path) -> bool:
    relative = below_vault(vault, path)
    return relative is not None and _is_note_path(relative)


def is_linked_note(vault: Path, path: Path) -> bool:
    """True for a path in a note folder that goes through a link. The file is never read.

    It may be gone or out of reach: see ``leads_nowhere``. ``os.path.islink`` does not raise for a
    folder that cannot be read, so one such note cannot stop the work on the others.
    """
    return _in_note_folder(vault, path) and (os.path.islink(path) or os.path.islink(path.parent))


def leads_nowhere(path: Path) -> bool:
    """True when the file behind a link is gone. Not being allowed to look does not prove that."""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError as exc:
        return exc.errno == errno.ELOOP
    return False


def out_of_reach(vault: Path, path: Path) -> bool:
    """True for a path in a note folder that we may not look at, so nobody can say if the note is there."""
    return _in_note_folder(vault, path) and not os.path.exists(path) and not leads_nowhere(path)


def link_of(path: Path) -> Path:
    """The link a linked note is reached through: the note itself, or its folder."""
    return path if os.path.islink(path) else path.parent


def link_out(vault: Path, *paths: Path) -> str | None:
    """Why nothing may be written to one of *paths*: a link takes it out of the vault. Or None."""
    for path in paths:
        # Not ``resolve``: before Python 3.13 it raises for a link that leads to itself.
        real = Path(os.path.realpath(path))
        if not real.is_relative_to(os.path.realpath(vault)) and below_vault(vault, real) is None:
            return f"{path} is reached through a link that leads out of the vault. Put the real one in the vault."
    return None


def index_link_out(db_path: Path) -> str | None:
    """`link_out` for the index and the files SQLite puts next to it."""
    files = [db_path.with_name(db_path.name + end) for end in ("", "-wal", "-shm", "-journal")]
    return link_out(db_path.parent.parent, *files)


def _note_files(folder: Path) -> list[Path]:
    """The .md files in a note folder. An empty list when it is missing or cannot be read."""
    return sorted(folder.glob("*.md")) if os.path.isdir(folder) else []


def linked_notes(vault: Path) -> list[Path]:
    """Every note refused for being a link, so the CLI can say so instead of staying silent."""
    return [
        path for folder in NODE_FOLDERS for path in _note_files(vault / folder)
        if is_linked_note(vault, path) and not leads_nowhere(path)
    ]


def _is_locked(folder: Path) -> bool:
    """True for a note folder of the vault itself that may not be listed or entered."""
    return os.path.isdir(folder) and not os.path.islink(folder) and not os.access(folder, os.R_OK | os.X_OK)


def why_not(exc: sqlite3.Error) -> str:
    """Why a write to the index failed and what to do, in words that follow "because".

    Only a busy or locked index is the doing of another program.
    """
    # The low byte is the main code; the rest of the number only adds detail.
    if getattr(exc, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return IN_USE
    return f"of this problem: {exc}. Fix it, then run `all41n14lla reconcile`."


def folder_for(node_type: NodeType) -> str:
    """Return the plural folder name for a NodeType."""
    return f"{node_type.value}s"


class Storage:
    """Context-managed wrapper around the SQLite index."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._conn: sqlite3.Connection | None = None
        self.unread: list[Path] = []  # folders and notes the last ``reconcile`` could not read

    def __enter__(self) -> Self:
        refused = index_link_out(self.db_path)
        if refused:
            raise ValueError(refused)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        self._conn = conn
        self._upgrade()
        conn.executescript(SCHEMA)
        self._learn_sources()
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

    def _notes_behind(self, rows: Iterable[sqlite3.Row]) -> Iterator[tuple[str, MemoryNode]]:
        """Id and note of each row. One whose file is gone or unreadable is skipped; ``reconcile`` drops it later."""
        for row in rows:
            try:
                path = Path(row["path"])
                if inside_vault(self.db_path.parent.parent, path):
                    yield row["id"], MemoryNode.from_file(path)
            except (OSError, ValueError) as exc:
                logger.debug("index upgrade: skipping %s: %s", row["path"], exc)

    def _upgrade(self) -> None:
        """Bring an index from an older version up to date: the ``answers`` column of 0.2.3, and ``source`` after it.

        All or nothing: a full-text table that is there but empty looks finished, and then no rule comes back.
        """
        def old() -> list[bool]:
            return [_lacks(self.conn, "nodes_fts", "answers"), _lacks(self.conn, "nodes", "source")]

        if not any(old()):
            return
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            no_answers, no_source = old()  # again: another program may have done it while this one waited
            if no_source:
                self.conn.execute("ALTER TABLE nodes ADD COLUMN source TEXT DEFAULT '?'")
            if no_answers:
                self.conn.execute("DROP TABLE nodes_fts")
                self.conn.execute(FTS)
                for ident, node in self._notes_behind(self.conn.execute("SELECT id, path FROM nodes").fetchall()):
                    self._index_text(ident, node)

    def _learn_sources(self) -> None:
        """Ask the files who the notes are from that an older version wrote. Usually there are none."""
        rows = self.conn.execute("SELECT id, path FROM nodes WHERE source = ?", (NOT_KNOWN,)).fetchall()
        learned = [
            (node.source, ident, NOT_KNOWN) for ident, node in self._notes_behind(rows) if node.source != NOT_KNOWN
        ]
        if learned:
            try:
                with self.conn:
                    self.conn.executemany("UPDATE nodes SET source = ? WHERE id = ? AND source = ?", learned)
            except sqlite3.OperationalError as exc:  # another program is writing. They stay unknown, and that is safe
                logger.debug("the sources of %d notes are read again next time: %s", len(learned), exc)

    def _secure_fts(self) -> None:
        """Make FTS5 wipe deleted text. Called by the writes that delete, inside their transaction.

        The setting is stored in the index, so it is written once. Setting it on open would make
        every read wait for the write lock.
        """
        if sqlite3.sqlite_version_info < (3, 42, 0):
            return
        row = self.conn.execute("SELECT v FROM nodes_fts_config WHERE k = 'secure-delete'").fetchone()
        if row is None or not row["v"]:
            self.conn.execute("INSERT INTO nodes_fts(nodes_fts, rank) VALUES('secure-delete', 1)")

    def upsert_node(self, node: MemoryNode) -> None:
        if node.path is None:
            raise ValueError("Node must be written to disk (node.path set) before indexing")
        with self.conn:
            previous = self.conn.execute(
                "SELECT id FROM nodes WHERE path = ? AND id != ?", (str(node.path), node.id)
            ).fetchone()
            if previous:
                self._remove_rows(previous["id"])
            self._index(node)

    def _index(self, node: MemoryNode) -> None:
        self.conn.execute(
            """
            INSERT INTO nodes (id, type, path, created, updated, stale, decay, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                type    = excluded.type,
                path    = excluded.path,
                updated = excluded.updated,
                stale   = excluded.stale,
                decay   = excluded.decay,
                source  = excluded.source
            """,
            (
                node.id,
                node.type.value,
                str(node.path),
                node.created.isoformat(),
                node.updated.isoformat(),
                int(node.stale),
                node.decay,
                node.source,
            ),
        )
        self._secure_fts()
        self.conn.execute("DELETE FROM nodes_fts WHERE id = ?", (node.id,))
        self._index_text(node.id, node)

    def _index_text(self, ident: str, node: MemoryNode) -> None:
        self.conn.execute(
            "INSERT INTO nodes_fts (id, content, tags, answers) VALUES (?, ?, ?, ?)",
            (ident, node.content, " ".join(node.tags), "\n".join(node.answers)),
        )

    def delete_node(self, node_id: str) -> bool:
        with self.conn:
            return self._remove_rows(node_id)

    def _remove_rows(self, node_id: str) -> bool:
        self._secure_fts()
        cur = self.conn.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
        self.conn.execute("DELETE FROM nodes_fts WHERE id = ?", (node_id,))
        self.conn.execute("DELETE FROM edges WHERE src_id = ? OR dst_id = ?", (node_id, node_id))
        return cur.rowcount > 0

    def finish_erasure(self) -> str | None:
        """Clear deleted text out of the index files. None when that worked, else why not (``why_not``).

        It does not raise when the index is busy, read-only or out of room: the files are already gone,
        and the caller still owes a receipt.
        """
        try:
            with self.conn:
                self.conn.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('optimize')")
            busy = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            return IN_USE if busy else None
        except sqlite3.Error as exc:
            logger.warning("Index not scrubbed: %s", exc)
            return why_not(exc)

    def check_writable(self) -> None:
        """Raise ``sqlite3.Error`` when the index cannot be changed now."""
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.rollback()

    def get_node_row(self, node_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()

    def find_rows(self, ident: str, exact: bool = False) -> list[sqlite3.Row]:
        """Every note whose id starts with *ident*. A whole UUID, or any id with *exact*, means that one only.

        A short id that is also the start of others finds them all. Any file can take the first 8
        characters of another note as its id, and then the wrong note would go.
        """
        if exact or len(ident) >= UUID_CHARS:
            row = self.get_node_row(ident)
            if row or exact:
                return [row] if row else []
        like = ident.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return self.conn.execute("SELECT * FROM nodes WHERE id LIKE ? ESCAPE '\\'", (f"{like}%",)).fetchall()

    def indexed_text(self, ident: str) -> str | None:
        """The text of a note as the index last saw it: all that is known of a link, or of a note without a file."""
        row = self.conn.execute("SELECT content FROM nodes_fts WHERE id = ?", (ident,)).fetchone()
        return row["content"] if row else None

    def _note_paths(self) -> dict[str, Path]:
        return {row["id"]: Path(row["path"]) for row in self.conn.execute("SELECT id, path FROM nodes")}

    def linked_rows(self, vault: Path) -> dict[str, Path]:
        """Id and path of every indexed note that goes through a link, even one that leads nowhere."""
        return {ident: path for ident, path in self._note_paths().items() if is_linked_note(vault, path)}

    def list_nodes(self, node_type: NodeType | None = None) -> list[sqlite3.Row]:
        if node_type is not None:
            sql = "SELECT * FROM nodes WHERE type = ? ORDER BY updated DESC"
            return self.conn.execute(sql, (node_type.value,)).fetchall()
        return self.conn.execute(
            "SELECT * FROM nodes ORDER BY updated DESC"
        ).fetchall()

    def reconcile(self, vault_path: Path) -> tuple[int, int]:
        """Scan vault folders, reindex every valid file, drop rows whose files vanished.

        A note that is only there through a link is not read, and its row and edges stay unless
        the file is gone. The same for a note that cannot be read or is broken: that does not prove
        that it is gone. ``unread`` names those afterwards, but not a broken file that never was in
        the index. Edges to an id without a row are removed. Returns ``(indexed, removed)``.
        """
        vault_path = Path(vault_path)
        known = self._note_paths()
        seen: set[str] = set()
        broken: list[Path] = []
        self.unread = []
        indexed = 0
        for name in NODE_FOLDERS:
            folder = vault_path / name
            if _is_locked(folder):
                self.unread.append(folder)
                continue
            for md_file in _note_files(folder):
                if not inside_vault(vault_path, md_file):
                    continue
                try:
                    node = MemoryNode.from_file(md_file)
                    self.upsert_node(node)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    logger.debug("cannot read %s: %s", md_file, exc)
                    self.unread.append(md_file)
                    continue
                except ValueError as exc:
                    logger.debug("skipping unparsable memory %s: %s", md_file, exc)
                    broken.append(md_file)
                    continue
                seen.add(node.id)
                indexed += 1
        kept = {
            ident for ident, path in self.linked_rows(vault_path).items() if not leads_nowhere(path)
        }
        if broken:
            were_notes = {below_vault(vault_path, path) for path in known.values()}
            self.unread += [path for path in broken if path.relative_to(vault_path) in were_notes]
        unread = {path.relative_to(vault_path) for path in self.unread}
        existing: set[str] = set()
        for ident, path in self._note_paths().items():
            existing.add(ident)
            relative = below_vault(vault_path, path) if unread else None
            if relative is not None and (relative in unread or relative.parent in unread):
                kept.add(ident)
        stale_ids = existing - seen - kept
        for sid in stale_ids:
            self.delete_node(sid)
        with self.conn:
            self.conn.execute(
                "DELETE FROM edges WHERE src_id NOT IN (SELECT id FROM nodes)"
                " OR dst_id NOT IN (SELECT id FROM nodes)"
            )
        return indexed, len(stale_ids)

    def increment_edges(self, node_ids: list[str]) -> int:
        """Increment pairwise edge weights for a list of co-occurring node ids.

        Pairs are stored in canonical order (smaller id first) so that a given
        pair of ids always maps to a single row. Called by ``remember episode``
        when the episode's ``links`` field names related nodes — the edges
        table accumulates the co-occurrence signal the ``consolidate`` pass
        will promote into patterns in v0.2.

        Pairs grow with the square of the list, so only the first ``MAX_LINKS`` ids count. An id
        without a note is left out: it can be any text, and no forget would clear it.

        Returns the number of pair updates written.
        """
        unique_ids = list(dict.fromkeys(node_ids))[:MAX_LINKS]
        unique_ids = [ident for ident in unique_ids if self.get_node_row(ident)]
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
