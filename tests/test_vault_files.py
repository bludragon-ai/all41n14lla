"""Files in the vault that are broken, hostile or no files at all, and the text an index may keep."""
import json
import math
import os
import tracemalloc
from pathlib import Path

import pytest
from typer.testing import CliRunner

from all41n14lla import server
from all41n14lla.cli import app
from all41n14lla.devour import analyze, consume, existing_source_hashes
from all41n14lla.engine import nodes
from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.storage import Storage, default_db_path
from all41n14lla.evolve import evolution
from tests.conftest import in_time

BROKEN = '---\nid: "x\n---\ntext\n'
needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this system has no pipes in folders")


def run(vault, *args, **more):
    return in_time(lambda: CliRunner().invoke(app, [*args, "--vault", str(vault)], **more), 30)


def edges(vault):
    with Storage(default_db_path(vault)) as db:
        return {(r["src_id"], r["dst_id"]): r["weight"] for r in db.conn.execute("SELECT * FROM edges")}


# ── links and edges ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("cli", [False, True])
def test_text_in_links_does_not_stay_in_the_index(scratch_vault, cli):
    real = server.remember("concept", "real")
    text = "uniqueforgottenterm " * 9
    if cli:
        assert run(scratch_vault, "remember", "episode", "x", "--links", f"{real['id']},{text}").exit_code == 0
        episode = server.recall("x", type="episode")[0]
    else:
        episode = server.remember("episode", "x", links=[real["id"], text])
    assert edges(scratch_vault) == {}
    assert server.inspect(real["id"])["neighbors"] == []
    assert server.forget(episode["id"])["deleted"]
    for path in default_db_path(scratch_vault).parent.glob("index.db*"):
        assert b"uniqueforgottenterm" not in path.read_bytes(), path.name


def test_reconcile_removes_edges_to_nothing(scratch_vault):
    one, two = (server.remember("concept", word)["id"] for word in ("one", "two"))
    server.remember("episode", "x", links=[one, two])
    pair = (min(one, two), max(one, two))
    with Storage(default_db_path(scratch_vault)) as db:  # as 0.2.3 left them
        db.conn.execute("INSERT INTO edges VALUES (?, 'uniqueforgottenterm', 1, '')", (one,))
        db.conn.execute("INSERT INTO edges VALUES ('uniqueforgottenterm', ?, 1, '')", (one,))
        db.conn.commit()
    assert run(scratch_vault, "reconcile").exit_code == 0
    assert edges(scratch_vault) == {pair: 1.0}
    assert b"uniqueforgottenterm" not in default_db_path(scratch_vault).read_bytes()


# ── broken notes ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text", [
    BROKEN,
    "no front matter",
    "---\ntype: concept\n---\nno id",
    "---\nid: a\ntype: nonsense\n---\n",
    "---\nid: a\ntype: concept\ncreated: soon\n---\n",
    "---\n- a list\n---\n",
    "---\nid: a\ntype: concept\nx: " + "1:" * 30_000 + "1.5\n---\n",
    "{\n" + '"a": ' + "[" * 30_000 + "\n}\ntext",
])
def test_every_parse_failure_is_a_value_error(tmp_path, text):
    path = tmp_path / "note.md"
    path.write_text(text)
    with pytest.raises(ValueError):
        in_time(lambda: MemoryNode.from_file(path))
    path.write_bytes(b"---\nid: \xff\n---\n")
    with pytest.raises(ValueError):
        MemoryNode.from_file(path)


def test_reconcile_goes_on_after_a_broken_file_that_was_never_a_note(scratch_vault):
    good = server.remember("concept", "words")
    gone = server.remember("concept", "gone")
    Path(gone["path"]).unlink()
    (scratch_vault / "concepts/a.md").write_text(BROKEN)
    result = run(scratch_vault, "reconcile")
    assert result.exit_code == 0 and "indexed 1 files, removed 1 stale" in result.output, result.exception
    assert server.recall("words")[0]["id"] == good["id"]


@pytest.mark.parametrize("text", [BROKEN, "", "only text now"])
def test_reconcile_keeps_and_names_a_note_that_broke(scratch_vault, text):
    rule = server.remember("constraint", "never on Friday", tags=["deploy"])
    other = server.remember("concept", "other")
    server.remember("episode", "x", links=[rule["id"], other["id"]])
    before = edges(scratch_vault)
    whole = Path(rule["path"]).read_text()
    Path(rule["path"]).write_text(text)
    result = run(scratch_vault, "reconcile")
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.exception
    assert rule["path"] in "".join(result.output.split())
    assert "indexed 2 files, removed 0 stale" in result.output
    assert len(before) == 1 and edges(scratch_vault) == before
    with Storage(default_db_path(scratch_vault)) as db:
        assert db.get_node_row(rule["id"])
    Path(rule["path"]).write_text(whole)
    assert run(scratch_vault, "reconcile").exit_code == 0
    assert server.recall("deploy")[0]["floor"] is True


@pytest.mark.parametrize("field, values", [
    ("decay", [".nan", "'nan'", ".inf", "-.inf", "1.0e+999", "1" + "0" * 400, "word", "[]", "2026-01-01", "~", "true"]),
    # Go and .NET write the first of these for "none".
    ("created", ["0001-01-01T00:00:00Z", "0001-01-01T00:00:00+23:59", "'0001-01-01T00:00:00'", "'9999-12-31T23:59:59-23:59'"]),
    ("created", ["0001-01-01", "'2026-01-01T00:00:00'", ".nan", "[]", "12345"]),
    ("updated", ["0001-01-01T00:00:00Z", "'2026-01-01T00:00:00'", ".nan"]),
    ("id", ['"\\0"', '""', "~", ".nan", "[]", "{}", "true", '"a\\nb"', "x" * 60_000]),
    ("tags", ["[.nan, ~, [a], {b: c}]", '["\\0"]', "word", ".inf"]),
    ("answers", ["[.nan, ~, [a]]", '["\\0"]', "word"]),
    ("source", ["[a]", "{a: b}", '"\\0"', ".nan"]),
    ("stale", [".nan", "word", "[]"]),
])
@pytest.mark.parametrize("kind", ["concept", "constraint", "episode", "pattern"])
def test_no_value_stops_reconcile_or_recall(scratch_vault, field, values, kind):
    """The index takes no NaN and a date can be too early to count from, and one such note stopped them all."""
    for number, value in enumerate(values):
        fields = {"id": f"note-{number}", "tags": "[kettle]", "created": "2026-01-01T00:00:00Z", field: value}
        front = "\n".join(f"{name}: {text}" for name, text in fields.items())
        (scratch_vault / f"{kind}s/{number}.md").write_text(f"---\ntype: {kind}\n{front}\n---\nkettle\n")
    with Storage(default_db_path(scratch_vault)) as db:
        assert db.reconcile(scratch_vault) == (len(values), 0)
        assert all(math.isfinite(row["decay"]) for row in db.list_nodes())
    found = server.recall("kettle", limit=50)
    assert len(found) == len(values)
    json.dumps(found, allow_nan=False)


def test_a_broken_note_is_named_when_a_copy_took_its_place(scratch_vault):
    saved = server.remember("concept", "words")
    copy = scratch_vault / "concepts/a-copy.md"
    copy.write_bytes(Path(saved["path"]).read_bytes())
    Path(saved["path"]).write_text(BROKEN)
    result = run(scratch_vault, "reconcile")
    assert result.exit_code == 1 and saved["path"] in "".join(result.output.split())


@pytest.mark.parametrize("cli", [False, True])
def test_recall_skips_a_broken_note(scratch_vault, cli):
    for kind in ("concept", "constraint"):
        bad = server.remember(kind, "deploy words", tags=["deploy"])
        good = server.remember(kind, "deploy words", tags=["deploy"])
        Path(bad["path"]).write_text(BROKEN)
        if cli:
            result = run(scratch_vault, "recall", "deploy", "--type", kind)
            assert result.exit_code == 0 and good["id"][:8] in result.output, result.exception
            result = run(scratch_vault, "inspect", bad["id"])
            assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.exception
        else:
            assert [hit["id"] for hit in server.recall("deploy", type=kind)] == [good["id"]]
            answer = server.inspect(bad["id"])
            assert answer["node"] is None and "cannot be read" in answer["error"]


def test_every_reader_skips_a_note_that_grew_too_large(scratch_vault):
    """That is an OSError, not the ValueError of a broken note."""
    for kind in ("concept", "constraint"):
        bad, good = (server.remember(kind, "deploy words", tags=["deploy"]) for _ in range(2))
        os.truncate(bad["path"], 6 * 1024 * 1024)
        assert [hit["id"] for hit in server.recall("deploy", type=kind)] == [good["id"]]


@pytest.mark.parametrize("large", [False, True])
def test_doctor_and_an_old_index_skip_a_note_that_broke(scratch_vault, large):
    bad, good = (server.remember("constraint", "words", tags=["deploy"]) for _ in range(2))
    if large:
        os.truncate(bad["path"], 6 * 1024 * 1024)
    else:
        Path(bad["path"]).write_text(BROKEN)
    result = run(scratch_vault, "doctor")
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert "(1 constraints indexed)" in result.output
    with Storage(default_db_path(scratch_vault)) as db:  # as 0.2.2 made it
        db.conn.execute("DROP TABLE nodes_fts")
        db.conn.execute("CREATE VIRTUAL TABLE nodes_fts USING fts5(id UNINDEXED, content, tags, tokenize='porter')")
        db.conn.commit()
    with Storage(default_db_path(scratch_vault)) as db:
        assert [r["id"] for r in db.conn.execute("SELECT id FROM nodes_fts")] == [good["id"]]


BOMB = "a: &a [x,x,x,x,x,x,x,x,x]\n" + "".join(
    f"{b}: &{b} [{','.join([f'*{a}'] * 9)}]\n" for a, b in zip("abcdefgh", "bcdefghi", strict=True)
)
MERGE = "a: &a {x: 1}\n" + "".join(
    f"{b}: &{b} {{<<: [{','.join([f'*{a}'] * 9)}]}}\n" for a, b in zip("abcdefgh", "bcdefghi", strict=True)
)


@pytest.mark.parametrize("front", [
    f"{BOMB}id: *i\ntype: concept",
    f"{BOMB}id: a\ntype: concept\ntags: *i",
    f"{MERGE}id: a\ntype: concept",
    "id: a\ntype: concept\nx: " + "[" * 20_000 + "]" * 20_000,
    "id: a\ntype: concept\nx: " + "{a: " * 10_000 + "}" * 10_000,
    "id: a\ntype: concept\nx:\n  " + "- " * 20_000 + "a",
], ids=["id", "tags", "merge", "lists", "maps", "dashes"])
def test_a_yaml_bomb_costs_nothing(scratch_vault, front):
    """In another process, so that a bomb that goes off cannot take the tests with it."""
    import subprocess
    import sys

    path = scratch_vault / "concepts/bomb.md"
    path.write_text(f"---\n{front}\n---\ntext\n")
    script = (
        "import sys, tracemalloc\n"
        "from pathlib import Path\n"
        "from all41n14lla.engine.nodes import MemoryNode\n"
        "tracemalloc.start()\n"
        "try:\n"
        "    MemoryNode.from_file(Path(sys.argv[1]))\n"
        "except ValueError:\n"
        "    assert tracemalloc.get_traced_memory()[1] < 50_000_000\n"
        "else:\n"
        "    raise SystemExit('read as a note')\n"
    )
    done = subprocess.run([sys.executable, "-c", script, str(path)], timeout=10, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-300:]
    assert run(scratch_vault, "reconcile").exit_code == 0


# ── one reader ───────────────────────────────────────────────────────────────
@needs_fifo
def test_a_pipe_in_the_vault_stops_nothing(scratch_vault, tmp_path):
    from all41n14lla.watcher import VaultEventHandler

    target = server.remember("concept", "words")
    pipe = scratch_vault / "concepts/pipe.md"
    os.mkfifo(pipe)
    (scratch_vault / "folder.md").mkdir()
    assert run(scratch_vault, "reconcile").exit_code == 0
    in_time(lambda: VaultEventHandler(scratch_vault)._upsert(pipe))
    assert in_time(lambda: existing_source_hashes(scratch_vault)) == set()
    assert in_time(lambda: evolution(scratch_vault)).concepts == 1
    assert in_time(lambda: server.forget(target["id"]))["deleted"] is True
    (scratch_vault / ".all41n14lla/erasures").mkdir(exist_ok=True)
    os.mkfifo(scratch_vault / ".all41n14lla/erasures/pipe.json")
    assert run(scratch_vault, "reconcile").exit_code == 0
    os.mkfifo(scratch_vault / "PERSONA.md")
    assert in_time(server.identity)["persona"] is None
    os.mkfifo(tmp_path / "pipe.md")
    assert in_time(lambda: analyze(tmp_path / "pipe.md")).candidates == []


@needs_fifo
@pytest.mark.parametrize("who", ["note", "devoured file", "receipt", "persona"])
def test_a_file_swapped_for_a_pipe_after_the_check(scratch_vault, tmp_path, monkeypatch, who):
    """The check before the open sees a file, the open finds a pipe."""
    plain = tmp_path / "plain.md"
    plain.write_text("plain")
    folder = {"note": "concepts", "devoured file": "in", "receipt": ".all41n14lla/erasures", "persona": ""}[who]
    (scratch_vault / folder).mkdir(exist_ok=True)
    pipe = scratch_vault / folder / {"receipt": "pipe.json", "persona": "PERSONA.md"}.get(who, "pipe.md")
    os.mkfifo(pipe)
    stat = os.stat
    monkeypatch.setattr(os, "stat", lambda path, **more: stat(plain if Path(str(path)) == pipe else path, **more))
    monkeypatch.setattr(Path, "stat", lambda self, **more: stat(plain if self == pipe else self, **more))
    monkeypatch.setattr(Path, "is_file", lambda self: self == pipe or os.path.isfile(self))
    if who == "note":
        with pytest.raises(ValueError):
            in_time(lambda: MemoryNode.from_file(pipe))
    elif who == "devoured file":
        assert in_time(lambda: analyze(pipe.parent)).files_skipped == 1
    elif who == "receipt":
        assert run(scratch_vault, "reconcile").exit_code == 0
    else:
        assert in_time(server.identity)["persona"] is None


def big(path, node_id="big", size=6 * 1024 * 1024):
    path.write_text(f"---\nid: {node_id}\ntype: concept\n---\n" + "x" * size)
    return path


def test_a_file_over_5_mb_is_not_read(scratch_vault):
    path = big(scratch_vault / "concepts/big.md")
    os.truncate(path, 60 * 1024 * 1024)
    tracemalloc.start()
    with pytest.raises(OSError, match="5 MB"):
        MemoryNode.from_file(path)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 12 * 1024 * 1024
    big(path, size=5 * 1024 * 1024 - 100)
    assert MemoryNode.from_file(path).id == "big"


@pytest.mark.parametrize("cli", [False, True])
@pytest.mark.parametrize("large", [False, True])
def test_a_persona_that_cannot_be_read_gives_a_reason(scratch_vault, large, cli):
    persona = scratch_vault / "PERSONA.md"
    persona.write_bytes(b"\xff")
    if large:
        os.truncate(persona, 6 * 1024 * 1024)
    if cli:
        result = run(scratch_vault, "persona")
        assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.exception
        assert "PERSONA.md cannot be read" in " ".join(result.output.split())
    else:
        answer = server.identity()
        assert answer["persona"] is None and "PERSONA.md cannot be read" in str(answer)


def test_a_receipt_nested_very_deep_is_passed_over(scratch_vault):
    folder = scratch_vault / ".all41n14lla/erasures"
    folder.mkdir()
    (folder / "deep.json").write_text("[" * 200_000)
    result = run(scratch_vault, "reconcile")
    assert result.exit_code == 0, result.exception


def test_front_matter_over_64_kb_is_refused(tmp_path):
    path = tmp_path / "note.md"
    for size, fine in ((65_000, True), (66_000, False)):
        path.write_text(f"---\nid: a\ntype: concept\nx: {'y' * size}\n---\ntext")
        if fine:
            assert MemoryNode.from_file(path).id == "a"
        else:
            with pytest.raises(ValueError):
                MemoryNode.from_file(path)


@pytest.mark.parametrize("what", [{"content": "x" * (5 * 1024 * 1024 + 1)}, {"content": "x", "answers": ["y" * 70_000]}])
def test_a_note_that_could_not_be_read_back_is_not_written(scratch_vault, what):
    """Or an agent could save a note that nobody can forget."""
    with pytest.raises(ValueError, match="Not saved"):
        server.remember("concept", **what)
    assert not list((scratch_vault / "concepts").iterdir())
    if "answers" in what:
        result = run(scratch_vault, "remember", "concept", "x", "--answer", what["answers"][0])
        assert result.exit_code == 1 and "Not saved" in result.output, result.exception
        assert not list((scratch_vault / "concepts").iterdir())


def test_the_episode_of_a_very_large_meal_can_be_read_back(scratch_vault, tmp_path):
    doc = tmp_path / "rules.md"
    doc.write_text("".join(f"- Never repeat step {i}\n" for i in range(1900)))
    written = consume(scratch_vault, analyze(doc), None, say=lambda line: None)
    assert len(written) == 1902
    assert MemoryNode.from_file(written[-1].path).content.count("1901 memories")


def test_line_ends_are_read_as_before(tmp_path):
    path = tmp_path / "note.md"
    path.write_bytes(b"\r\n---\r\nid: a\r\ntype: concept\r\n---\r\none\r\ntwo\rthree\r\n")
    assert MemoryNode.from_file(path).content == "one\ntwo\nthree"


# ── source_hash ──────────────────────────────────────────────────────────────
def test_text_in_a_note_does_not_count_as_devoured(scratch_vault, tmp_path):
    doc = tmp_path / "doc.md"
    doc.write_text("# T\n\nOne idea.\n")
    digest = analyze(doc).candidates[0].source_hash
    server.remember("concept", f"source_hash: {digest}")
    server.remember("concept", "x", answers=[f"\nsource_hash: {digest}\n"])
    assert existing_source_hashes(scratch_vault) == set()
    assert evolution(scratch_vault).devoured == 0
    consume(scratch_vault, analyze(doc), None, say=lambda line: None)
    assert existing_source_hashes(scratch_vault) == {digest}
    assert evolution(scratch_vault).devoured == 1
    assert analyze(doc, existing_source_hashes(scratch_vault)).already_devoured == 1


def test_a_hash_far_down_in_the_front_matter_is_found(scratch_vault):
    node = MemoryNode(type=NodeType.CONCEPT, content="x", answers=["a" * 3000], source="a.md", source_hash="0" * 64)
    node.write(scratch_vault / "concepts/a.md")
    assert existing_source_hashes(scratch_vault) == {"0" * 64}
    assert nodes.MemoryNode.from_file(node.path).source_hash == "0" * 64
