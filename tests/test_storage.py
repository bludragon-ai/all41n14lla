"""Lifecycle + reconcile tests for Storage."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from all41n14lla.engine import storage as storage_module
from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.search import search
from all41n14lla.engine.storage import (
    NODE_FOLDERS,
    Storage,
    default_db_path,
    folder_for,
)


def _make_vault(root: Path) -> Path:
    for folder in NODE_FOLDERS:
        (root / folder).mkdir(parents=True, exist_ok=True)
    return root


def test_schema_initialized(tmp_path: Path):
    db = tmp_path / "index.db"
    with Storage(db) as s:
        names = {
            row["name"]
            for row in s.conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','index')"
            ).fetchall()
        }
    assert {"nodes", "nodes_fts", "edges"}.issubset(names)


def test_write_read_update_delete(tmp_path: Path):
    vault = _make_vault(tmp_path / "vault")
    db = default_db_path(vault)

    node = MemoryNode(
        type=NodeType.CONCEPT,
        content="Memory should live on disk.",
        tags=["thesis", "architecture"],
    )
    node.write(vault / folder_for(NodeType.CONCEPT) / f"{node.id}.md")

    with Storage(db) as s:
        s.upsert_node(node)
        row = s.get_node_row(node.id)
        assert row is not None
        assert row["type"] == "concept"

        # Update path (simulate re-save)
        node.updated = node.updated.replace(microsecond=999999)
        s.upsert_node(node)
        assert s.get_node_row(node.id) is not None

        # Delete
        assert s.delete_node(node.id) is True
        assert s.get_node_row(node.id) is None


def test_fts_search_finds_match(tmp_path: Path):
    vault = _make_vault(tmp_path / "vault")
    db = default_db_path(vault)

    concept = MemoryNode(
        type=NodeType.CONCEPT,
        content="Portable memory for AI agents lives in markdown.",
        tags=["portability"],
    )
    episode = MemoryNode(
        type=NodeType.EPISODE,
        content="Wrote the first test for storage reconciliation.",
        tags=["test", "storage"],
    )
    concept.write(vault / folder_for(NodeType.CONCEPT) / f"{concept.id}.md")
    episode.write(vault / folder_for(NodeType.EPISODE) / f"{episode.id}.md")

    with Storage(db) as s:
        s.upsert_node(concept)
        s.upsert_node(episode)

        hits = search(s, "markdown")
        ids = [n.id for n, _ in hits]
        assert concept.id in ids

        hits_typed = search(s, "storage", node_type=NodeType.EPISODE)
        ids_typed = [n.id for n, _ in hits_typed]
        assert episode.id in ids_typed
        assert concept.id not in ids_typed


def test_reconcile_picks_up_manual_file(tmp_path: Path):
    vault = _make_vault(tmp_path / "vault")
    db = default_db_path(vault)

    # Manual file — as if a user dropped one in Obsidian.
    manual = MemoryNode(
        type=NodeType.CONSTRAINT,
        content="Never commit secrets.",
        tags=["security"],
    )
    manual.write(vault / folder_for(NodeType.CONSTRAINT) / f"{manual.id}.md")

    with Storage(db) as s:
        indexed, removed = s.reconcile(vault)
        assert indexed == 1
        assert removed == 0
        assert s.get_node_row(manual.id) is not None


def test_reconcile_drops_vanished_files(tmp_path: Path):
    vault = _make_vault(tmp_path / "vault")
    db = default_db_path(vault)

    ghost = MemoryNode(type=NodeType.PATTERN, content="Soon to vanish.")
    ghost_path = vault / folder_for(NodeType.PATTERN) / f"{ghost.id}.md"
    ghost.write(ghost_path)

    with Storage(db) as s:
        s.upsert_node(ghost)
        ghost_path.unlink()
        _, removed = s.reconcile(vault)
        assert removed == 1
        assert s.get_node_row(ghost.id) is None


def _old_index(vault: Path) -> dict[str, str]:
    """Four rules, in an index from 0.2.3 that does not say who they are from. Ids by name."""
    ids = {}
    with Storage(default_db_path(vault)) as storage:
        for name, source in (("owner", None), ("devoured", "rules.md"), ("agent", "mcp"), ("broken", None)):
            node = MemoryNode(type=NodeType.CONSTRAINT, content=name, source=source)
            node.write(vault / "constraints" / f"{name}.md")
            storage.upsert_node(node)
            ids[name] = node.id
    (vault / "constraints/broken.md").write_text("no note")
    _by_hand(vault, "ALTER TABLE nodes DROP COLUMN source")
    return ids


def _by_hand(vault: Path, *statements: str) -> None:
    db = sqlite3.connect(default_db_path(vault))
    for statement in statements:
        db.execute(statement)
    db.commit()
    db.close()


NO_ANSWERS = (  # the full-text table of 0.2.2 and before
    "DROP TABLE nodes_fts", "CREATE VIRTUAL TABLE nodes_fts USING fts5(id UNINDEXED, content, tags, tokenize='porter')",
)


def _sources(storage: Storage) -> dict[str, str | None]:
    return {row["id"]: row["source"] for row in storage.list_nodes()}


def test_an_index_that_does_not_say_who_wrote_a_rule_is_upgraded(tmp_path: Path):
    vault = _make_vault(tmp_path / "vault")
    ids = _old_index(vault)
    with Storage(default_db_path(vault)) as storage:
        assert _sources(storage) == {
            ids["owner"]: None, ids["devoured"]: "rules.md", ids["agent"]: "mcp",
            ids["broken"]: "?",  # nobody can say, so it does not count as the owner's
        }
        node = MemoryNode(type=NodeType.CONSTRAINT, content="mended", id=ids["broken"])
        node.write(vault / "constraints/broken.md")
        storage.reconcile(vault)
        assert _sources(storage)[ids["broken"]] is None


@pytest.mark.parametrize("step", ["_index_text", "_learn_sources"])
def test_an_upgrade_that_stops_half_way_starts_again(tmp_path: Path, monkeypatch, step):
    """A full-text table that is there but empty would look finished, and no rule would come back."""
    vault = _make_vault(tmp_path / "vault")
    ids = _old_index(vault)
    _by_hand(vault, *NO_ANSWERS)
    monkeypatch.setattr(Storage, step, lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError), Storage(default_db_path(vault)):
        pass
    monkeypatch.undo()
    with Storage(default_db_path(vault)) as storage:
        assert _sources(storage)[ids["agent"]] == "mcp"
        assert [node.id for node, _ in search(storage, "devoured")] == [ids["devoured"]]


def test_two_programs_may_upgrade_at_once(tmp_path: Path, monkeypatch):
    vault = _make_vault(tmp_path / "vault")
    ids = _old_index(vault)
    _by_hand(vault, *NO_ANSWERS)
    looked = []

    def lacks(*args):
        looked.append(real(*args))
        if len(looked) == 2:  # both columns are missing, and now the other one is quicker
            with Storage(default_db_path(vault)):
                pass
        return looked[-1]

    real = storage_module._lacks
    monkeypatch.setattr(storage_module, "_lacks", lacks)
    with Storage(default_db_path(vault)) as storage:
        assert looked[:2] == [True, True] and looked[-2:] == [False, False]
        assert _sources(storage)[ids["agent"]] == "mcp"
        assert [node.id for node, _ in search(storage, "agent")] == [ids["agent"]]


def test_a_note_that_an_older_version_indexed_is_not_the_owners(tmp_path: Path, monkeypatch):
    """After a step back to an older version, which does not name the source of what it writes."""
    vault = _make_vault(tmp_path / "vault")
    db = default_db_path(vault)
    nodes = [MemoryNode(type=NodeType.CONSTRAINT, content=name, source=source)
             for name, source in (("own", None), ("agent", "mcp"), ("odd", "?"), ("lost", None))]
    with Storage(db) as storage:
        for node in nodes:
            node.write(vault / "constraints" / f"{node.content}.md")
            storage.conn.execute(
                "INSERT INTO nodes (id, type, path, created, updated, stale, decay) VALUES (?, 'constraint', ?, '', '', 0, 0)",
                (node.id, str(node.path)),
            )
        storage.conn.commit()
        assert set(_sources(storage).values()) == {"?"}
    nodes[3].path.unlink()
    connect = sqlite3.connect
    writer = connect(db)
    writer.execute("BEGIN IMMEDIATE")
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda path: connect(path, timeout=0.05))
        with Storage(db) as storage:  # another program is writing, and that must not stop a recall
            assert set(_sources(storage).values()) == {"?"}
    writer.close()
    with Storage(db) as storage:
        assert [_sources(storage)[node.id] for node in nodes] == [None, "mcp", "?", "?"]
    with Storage(db) as storage:
        assert storage.conn.total_changes == 0, "there is nothing left to write, so nobody has to wait for it"


def test_opening_an_index_reads_no_file_that_it_knows(tmp_path: Path, monkeypatch):
    vault = _make_vault(tmp_path / "vault")
    node = MemoryNode(type=NodeType.CONSTRAINT, content="x")
    node.write(vault / "constraints/x.md")
    with Storage(default_db_path(vault)) as storage:
        storage.upsert_node(node)
    monkeypatch.setattr(MemoryNode, "from_file", lambda path: 1 / 0)
    with Storage(default_db_path(vault)) as storage:
        assert _sources(storage) == {node.id: None}


def test_what_another_program_learned_in_the_meantime_stays(tmp_path: Path, monkeypatch):
    vault = _make_vault(tmp_path / "vault")
    node = MemoryNode(type=NodeType.CONSTRAINT, content="x")
    node.write(vault / "constraints/x.md")
    with Storage(default_db_path(vault)) as storage:
        storage.upsert_node(node)
    _by_hand(vault, "UPDATE nodes SET source = '?'")
    real = MemoryNode.from_file

    def slowly(path):
        read = real(path)
        _by_hand(vault, "UPDATE nodes SET source = 'mcp'")
        return read

    monkeypatch.setattr(MemoryNode, "from_file", slowly)
    with Storage(default_db_path(vault)) as storage:
        assert _sources(storage) == {node.id: "mcp"}


def test_a_note_that_changes_hands_changes_in_the_index(tmp_path: Path):
    vault = _make_vault(tmp_path / "vault")
    node = MemoryNode(type=NodeType.CONSTRAINT, content="x", source="mcp")
    node.write(vault / "constraints/x.md")
    with Storage(default_db_path(vault)) as storage:
        storage.upsert_node(node)
        assert _sources(storage) == {node.id: "mcp"}
        node.source = None
        node.write(node.path)
        storage.reconcile(vault)
        assert _sources(storage) == {node.id: None}
