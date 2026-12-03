"""Second view (2026-12-02): a memory can carry ``answers``, the questions it answers.

They are indexed next to the content, so a question that shares no words with the note can
still find it. These tests pin the field's round trip, the index, the one-time migration of an
older index, both entry points, and the benchmark's direction.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import frontmatter
from typer.testing import CliRunner

from all41n14lla.cli import app
from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.retrieval import retrieve
from all41n14lla.engine.storage import NODE_FOLDERS, Storage, default_db_path, folder_for

NOTE = "The car's next oil change is due at 84,000 km; it takes 5W-30 synthetic."
QUESTION = "when does my vehicle need servicing"  # shares no indexed word with NOTE
ANSWERS = ["When does the vehicle need servicing?", "Which lubricant does it use?"]


def _vault(root: Path) -> Path:
    for folder in NODE_FOLDERS:
        (root / folder).mkdir(parents=True, exist_ok=True)
    return root


def _save(vault: Path, storage: Storage, answers: list[str]) -> MemoryNode:
    node = MemoryNode(type=NodeType.CONCEPT, content=NOTE, answers=answers)
    node.write(vault / folder_for(node.type) / f"{node.id}.md")
    storage.upsert_node(node)
    return node


def test_answers_round_trip_through_the_markdown_file(tmp_path: Path):
    node = MemoryNode(type=NodeType.CONCEPT, content=NOTE, answers=ANSWERS)
    path = node.write(tmp_path / "n.md")
    assert MemoryNode.from_file(path).answers == ANSWERS


def test_a_memory_without_answers_writes_no_answers_key(tmp_path: Path):
    path = MemoryNode(type=NodeType.CONCEPT, content=NOTE).write(tmp_path / "n.md")
    assert "answers" not in frontmatter.load(str(path)).metadata
    assert MemoryNode.from_file(path).answers == []


def test_a_differently_worded_question_finds_the_memory_only_with_answers(tmp_path: Path):
    plain, viewed = _vault(tmp_path / "plain"), _vault(tmp_path / "viewed")
    with Storage(default_db_path(plain)) as storage:
        _save(plain, storage, [])
        assert retrieve(storage, QUESTION).results == []
    with Storage(default_db_path(viewed)) as storage:
        node = _save(viewed, storage, ANSWERS)
        assert [n.id for n, _ in retrieve(storage, QUESTION).results] == [node.id]


def test_reconcile_picks_up_answers_added_by_hand(tmp_path: Path):
    vault = _vault(tmp_path)
    with Storage(default_db_path(vault)) as storage:
        node = _save(vault, storage, [])
        post = frontmatter.load(str(node.path))
        post.metadata["answers"] = ANSWERS
        Path(node.path).write_text(frontmatter.dumps(post), encoding="utf-8")
        storage.reconcile(vault)
        assert [n.id for n, _ in retrieve(storage, QUESTION).results] == [node.id]


def test_an_index_from_before_answers_is_migrated_and_keeps_every_memory(tmp_path: Path):
    vault = _vault(tmp_path)
    node = MemoryNode(type=NodeType.CONCEPT, content=NOTE, answers=ANSWERS)
    node.write(vault / folder_for(node.type) / f"{node.id}.md")
    db = default_db_path(vault)
    db.parent.mkdir(parents=True)
    old = sqlite3.connect(db)  # the 0.2.x shape: no answers column
    old.executescript(
        """
        CREATE TABLE nodes (id TEXT PRIMARY KEY, type TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
            created TEXT NOT NULL, updated TEXT NOT NULL, stale INTEGER NOT NULL DEFAULT 0,
            decay REAL NOT NULL DEFAULT 0.0);
        CREATE VIRTUAL TABLE nodes_fts USING fts5(id UNINDEXED, content, tags, tokenize='porter');
        """
    )
    old.execute(
        "INSERT INTO nodes VALUES (?, 'concept', ?, ?, ?, 0, 0.0)",
        (node.id, str(node.path), node.created.isoformat(), node.updated.isoformat()),
    )
    old.execute("INSERT INTO nodes_fts (id, content, tags) VALUES (?, ?, '')", (node.id, NOTE))
    old.commit()
    old.close()

    with Storage(db) as storage:  # opening it migrates; no reconcile needed
        assert [n.id for n, _ in retrieve(storage, "oil change").results] == [node.id]
        assert [n.id for n, _ in retrieve(storage, QUESTION).results] == [node.id]
    with Storage(db) as storage:  # a second open must not rebuild or duplicate
        count = storage.conn.execute("SELECT count(*) FROM nodes_fts").fetchone()[0]
        assert count == 1


def test_mcp_remember_takes_answers_and_recall_returns_them(tmp_path: Path, monkeypatch):
    vault = _vault(tmp_path)
    with Storage(default_db_path(vault)):
        pass
    monkeypatch.setenv("ALL41N14LLA_VAULT", str(vault))
    from all41n14lla.server import recall, remember

    saved = remember(type="concept", content=NOTE, answers=[*ANSWERS, "  ", ""])
    hits = recall(QUESTION)
    assert [h["id"] for h in hits] == [saved["id"]]
    assert hits[0]["answers"] == ANSWERS  # blanks dropped


def test_cli_remember_takes_repeated_answer_options(tmp_path: Path):
    vault = _vault(tmp_path)
    result = CliRunner().invoke(
        app,
        ["remember", "concept", NOTE, "-a", ANSWERS[0], "--answer", ANSWERS[1], "--vault", str(vault)],
    )
    assert result.exit_code == 0, result.output
    files = list((vault / "concepts").glob("*.md"))
    assert len(files) == 1
    assert MemoryNode.from_file(files[0]).answers == ANSWERS


def test_benchmark_second_view_beats_baseline_on_paraphrases_and_costs_nothing_on_direct():
    sys.path.insert(0, str(Path(__file__).parent.parent / "benchmarks"))
    try:
        import second_view
    finally:
        sys.path.pop(0)
    base, second = second_view.run(with_answers=False), second_view.run(with_answers=True)
    assert second["paraphrase"]["recall@5"] > base["paraphrase"]["recall@5"]
    assert second["paraphrase"]["mrr"] > base["paraphrase"]["mrr"]
    assert second["direct"]["recall@5"] >= base["direct"]["recall@5"]
    assert second["direct"]["mrr"] >= base["direct"]["mrr"]
