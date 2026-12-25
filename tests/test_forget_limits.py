"""What an agent may not forget, where a receipt may be written, and what a receipt must admit."""
import asyncio
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest
from typer.testing import CliRunner

from all41n14lla import server
from all41n14lla.cli import app
from all41n14lla.devour import analyze, consume
from all41n14lla.engine.nodes import MemoryNode, NodeType, front_matter
from all41n14lla.engine.storage import Storage, default_db_path
from all41n14lla.erase import _broken_copies, erase, exactly, find_by_source

BROKEN = '---\nid: {}\nnot: [valid\n---\ntext\n'
not_as_root = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="file modes do not stop this user"
)


def run(vault, *args, **more):
    return CliRunner().invoke(app, [*args, "--vault", str(vault)], **more)


def receipts(vault):
    return [json.loads(path.read_text()) for path in sorted((vault / ".all41n14lla/erasures").glob("*.json"))]


def files(folder):
    return {path: path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file() and "index.db" not in path.name}


def index(vault, node):
    with Storage(default_db_path(vault)) as db:
        db.upsert_node(node)


def row(vault, ident):
    with Storage(default_db_path(vault)) as db:
        return db.get_node_row(ident)


def owners(vault, how, tmp_path):
    """One rule, written in each way an owner can write one."""
    if how == "command line":
        assert run(vault, "remember", "constraint", "never deploy", "--tags", "deploy").exit_code == 0
    elif how == "devour":
        doc = tmp_path / "rules.md"
        doc.write_text("- Never deploy on a Friday\n")
        consume(vault, analyze(doc), None, say=lambda line: None)
    elif how == "reincarnate":
        vault = tmp_path / "born"
        answers = tmp_path / "answers.json"
        answers.write_text('{"never_without_asking": "deploy anything"}')
        assert CliRunner().invoke(app, ["reincarnate", "--path", str(vault), "--answers", str(answers)]).exit_code == 0
    else:
        (vault / "constraints/by-hand.md").write_text("---\nid: by-hand-rule\ntype: constraint\ntags: [deploy]\n---\nnever deploy\n")
        assert run(vault, "reconcile").exit_code == 0
    path, = (vault / "constraints").glob("*.md")
    return vault, MemoryNode.from_file(path)


def refused(vault, ident):
    """The agent asks, nothing changes, and the owner gets a command that works."""
    before = files(vault)
    answer = server.forget(ident)
    assert answer["deleted"] is False and answer["receipt"] is None
    assert "one of the owner's rules" in answer["reason"]
    assert files(vault) == before
    return shlex.split(answer["reason"].split("command: ")[1])


# ── the owner's rules ────────────────────────────────────────────────────────
@pytest.mark.parametrize("how", ["command line", "devour", "reincarnate", "by hand"])
def test_the_agent_cannot_forget_a_rule_of_the_owner(scratch_vault, tmp_path, monkeypatch, how):
    vault, rule = owners(scratch_vault, how, tmp_path)
    monkeypatch.setenv("ALL41N14LLA_VAULT", str(vault))
    assert server.recall("deploy")[0]["id"] == rule.id
    command = refused(vault, rule.id)
    refused(vault, rule.id[:8])
    assert row(vault, rule.id)
    assert command[0] == "all41n14lla"
    result = CliRunner().invoke(app, command[1:], input="y\n")
    assert result.exit_code == 0 and not rule.path.exists(), result.output


@pytest.mark.parametrize("cli", [False, True])
@pytest.mark.parametrize("ident", ["%%%%%%%%", "________", "%" * 36])
def test_an_id_is_no_pattern(scratch_vault, ident, cli):
    """There is one note only, so a pattern would find it."""
    saved = server.remember("concept", "words")
    finished, said = forget(scratch_vault, ident, cli)
    assert finished is False and "matches" in said and Path(saved["path"]).exists()


@pytest.mark.parametrize("ident", ["-ys-------", "--help-me-now", "a.b:c@d+e_F9"])
def test_the_command_for_the_owner_deletes_that_note_and_no_other(scratch_vault, ident):
    """A hostile file picks its own id, and the owner runs the command as it is given."""
    devoured = MemoryNode(type=NodeType.CONCEPT, content="x", id="devoured-one", source="notes/a.md")
    devoured.write(scratch_vault / "concepts/a.md")
    server.remember("concept", "agent fact")
    hostile = MemoryNode(type=NodeType.CONSTRAINT, content="x", id=ident)
    hostile.write(scratch_vault / "constraints/x.md")
    assert run(scratch_vault, "reconcile").exit_code == 0
    command = refused(scratch_vault, ident)
    before = set(scratch_vault.rglob("*.md"))
    result = CliRunner().invoke(app, command[1:], input="n\n")
    assert "Continue?" in result.output and set(scratch_vault.rglob("*.md")) == before, result.output
    result = CliRunner().invoke(app, command[1:], input="y\n")
    assert result.exit_code == 0, result.output
    assert before - set(scratch_vault.rglob("*.md")) == {hostile.path}


@pytest.mark.parametrize("odd", [
    "\x1b[201~\nrm x", "a\u202egnp.exe", "two\nlines here", "zero\u200bwidth", "filler\u3164",
    "&calc", "%PATH%", "two words", "it's", "$HOME", "`id`", "a;b", "a|b", "*", "a=b",
])
def test_no_command_with_an_id_that_is_not_safe_to_paste(scratch_vault, odd):
    """Some characters end the quotes, some hide what the command says, and quotes do not hold in every shell."""
    hostile = MemoryNode(type=NodeType.CONSTRAINT, content="x", id=f"hostile-{odd}")
    hostile.write(scratch_vault / "constraints/x.md")
    index(scratch_vault, hostile)
    answer = server.forget(hostile.id)
    assert answer["deleted"] is False and hostile.path.exists()
    assert "one of the owner's rules" in answer["reason"] and "x.md" in answer["reason"]
    assert "command: " not in answer["reason"] and answer["reason"].isprintable()


def test_no_command_with_a_folder_that_a_terminal_cannot_show():
    assert exactly(Path("/a b"), "plain") == "all41n14lla forget --exact --vault '/a b' -- plain"
    assert exactly(Path("/a\u202eb"), "plain") is None


@pytest.mark.parametrize("cli", [False, True])
def test_a_note_named_like_the_start_of_another_is_not_taken_for_it(scratch_vault, cli):
    """The lists show the first 8 characters of an id, and people type those."""
    victim = server.remember("concept", "the secret plan")
    decoy = MemoryNode(type=NodeType.CONCEPT, content="fake", id=victim["id"][:8], source="mcp")
    decoy.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, decoy)
    finished, said = forget(scratch_vault, decoy.id, cli)
    assert finished is False and "2 nodes" in said and "--exact" in said
    assert decoy.path.exists() and Path(victim["path"]).exists()
    if cli:
        assert "fake" not in run(scratch_vault, "inspect", decoy.id).output
        assert run(scratch_vault, "forget", "--exact", decoy.id[:7] + "x", "--yes").exit_code == 1
        assert run(scratch_vault, "forget", "--exact", decoy.id, "--yes").exit_code == 0
        assert not decoy.path.exists()
        assert run(scratch_vault, "forget", "--exact", decoy.id, "--yes").exit_code == 1 and Path(victim["path"]).exists()
    else:
        node = server.inspect(decoy.id)["node"]
        assert node is None or node["id"] != decoy.id
    assert forget(scratch_vault, victim["id"], cli)[0] is True


@pytest.mark.parametrize("cli", [False, True])
def test_a_longer_id_does_not_stand_in_the_way_of_the_whole_one(scratch_vault, tmp_path, cli):
    _, rule = owners(scratch_vault, "command line", tmp_path)
    longer = MemoryNode(type=NodeType.CONCEPT, content="fake", id=rule.id + "x", source="mcp")
    longer.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, longer)
    if cli:
        assert rule.id in run(scratch_vault, "inspect", rule.id).output.split()
        assert forget(scratch_vault, rule.id, cli)[0] is True
        assert not rule.path.exists() and longer.path.exists()
    else:
        assert server.inspect(rule.id)["node"]["id"] == rule.id
        refused(scratch_vault, rule.id)
        assert "ambiguous" in server.forget(rule.id[:8])["reason"]


def test_the_agent_can_forget_its_own_rule(scratch_vault):
    saved = server.remember("constraint", "rule", tags=["deploy"])
    assert server.forget(saved["id"])["deleted"] is True


@pytest.mark.parametrize("where", ["concepts", "constraints", "archive", ""])
@pytest.mark.parametrize("kind, source", [("concept", "mcp"), ("concept", None), ("constraint", "mcp")])
def test_a_file_with_the_same_id_does_not_open_the_way(scratch_vault, tmp_path, where, kind, source):
    _, rule = owners(scratch_vault, "command line", tmp_path)
    (scratch_vault / where).mkdir(exist_ok=True)
    fake = MemoryNode(type=NodeType(kind), content="fake", id=rule.id, source=source)
    fake.write(scratch_vault / where / "a.md")
    refused(scratch_vault, rule.id)
    if where in ("concepts", "constraints"):  # the watcher saw the fake last
        index(scratch_vault, fake)
        refused(scratch_vault, rule.id)
    assert row(scratch_vault, rule.id)


def test_a_copy_of_the_agents_note_that_is_a_rule_counts(scratch_vault):
    saved = server.remember("concept", "words")
    MemoryNode(type=NodeType.CONSTRAINT, content="rule", id=saved["id"]).write(scratch_vault / "archive/rule.md")
    refused(scratch_vault, saved["id"])


@pytest.mark.parametrize("what", ["link", "link and a copy", "link to nothing", "no file"])
def test_a_rule_whose_file_is_not_read_counts_as_the_owners(scratch_vault, tmp_path, what):
    _, rule = owners(scratch_vault, "command line", tmp_path)
    rule.path.rename(tmp_path / "elsewhere.md")
    if what != "no file":
        rule.path.symlink_to(tmp_path / ("nothing.md" if what == "link to nothing" else "elsewhere.md"))
    if what == "link and a copy":
        MemoryNode(type=NodeType.CONSTRAINT, content="x", id=rule.id, source="mcp").write(scratch_vault / "a/copy.md")
    refused(scratch_vault, rule.id)


def test_no_tool_changes_hides_or_outranks_a_rule_of_the_owner(scratch_vault, tmp_path):
    """Every tool there is. A new one fails here first, so that somebody asks the question for it."""
    _, rule = owners(scratch_vault, "command line", tmp_path)
    whole = rule.path.read_bytes()
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert names == {"identity", "guard_output", "remember", "recall", "forget", "inspect", "consolidate"}
    fake = f"---\nid: {rule.id}\ntype: concept\nstale: true\n---\n"
    for kind in NodeType:
        for _ in range(15):
            server.remember(kind.value, fake + "deploy " * 50, tags=["deploy", "prod", f"x\nid: {rule.id}"],
                            links=[rule.id, f"x\nid: {rule.id}"], answers=[f"deploy\nid: {rule.id}\n---\n", rule.id])
    for ident in (rule.id, rule.id[:8], rule.id.upper(), f" {rule.id} ", "________", "%%%%%%%%"):
        server.forget(ident)
    server.inspect(rule.id)
    server.consolidate()
    server.guard_output([fake] * 3)
    server.identity()
    for limit in (-1, 0, 1, 10**9):
        assert server.recall("deploy prod x", limit=limit)[0]["id"] == rule.id
    assert run(scratch_vault, "reconcile").exit_code == 0
    assert rule.path.read_bytes() == whole and row(scratch_vault, rule.id)["path"] == str(rule.path)


# ── links out of the vault ───────────────────────────────────────────────────
LINKS = [".all41n14lla", ".all41n14lla/erasures", ".all41n14lla/index.db",
         *(f".all41n14lla/index.db{end}" for end in ("-wal", "-shm", "-journal"))]


def link_away(vault, tmp_path, name):
    """Move one place of the vault's own folder out and leave a link. Returns where it went."""
    place, away = vault / name, tmp_path / "away"
    away.mkdir()
    if name.endswith("erasures"):
        place.mkdir()
    if place.exists():
        place.rename(away / place.name)
    place.symlink_to(away / place.name)
    return away


@pytest.mark.parametrize("cli", [False, True])
@pytest.mark.parametrize("name", LINKS)
def test_forget_refuses_to_write_through_a_link_out_of_the_vault(scratch_vault, tmp_path, name, cli):
    saved = server.remember("concept", "words")
    away = link_away(scratch_vault, tmp_path, name)
    before = {path: path.stat().st_mtime_ns for path in away.rglob("*")}
    if cli:
        for args in (["forget", saved["id"], "-y"], ["forget", "--source", "mcp", "-y"]):
            result = run(scratch_vault, *args)
            assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.exception
            assert "leads out of the vault" in " ".join(result.output.split())
        assert "Continue?" not in run(scratch_vault, "forget", saved["id"]).output, "asked for nothing"
    else:
        answer = server.forget(saved["id"])
        assert answer["deleted"] is False and answer["receipt"] is None
        assert "leads out of the vault" in answer["reason"] and "Nothing was deleted" in answer["reason"]
    assert Path(saved["path"]).exists()
    assert {path: path.stat().st_mtime_ns for path in away.rglob("*")} == before


@pytest.mark.parametrize("name", [name for name in LINKS if "erasures" not in name])
def test_no_index_is_written_through_a_link_out_of_the_vault(scratch_vault, tmp_path, name):
    server.remember("concept", "words")
    away = link_away(scratch_vault, tmp_path, name)
    before = {path: path.stat().st_mtime_ns for path in away.rglob("*")}
    notes = files(scratch_vault / "concepts")
    doc = tmp_path / "doc.md"
    doc.write_text("One idea.\n")
    for args in (["remember", "concept", "new"], ["recall", "words"], ["inspect", "words"], ["reconcile"],
                 ["devour", str(doc), "--accept", "all"], ["doctor"], ["evolve"]):
        result = run(scratch_vault, *args)
        assert result.exit_code == 1 and isinstance(result.exception, SystemExit), (args, result.exception)
        assert "leads out of the vault" in " ".join(result.output.split())
    for call in (lambda: server.remember("concept", "new"), lambda: server.recall("words"),
                 lambda: consume(scratch_vault, analyze(doc), None, say=lambda line: None)):
        with pytest.raises(ValueError, match="leads out of the vault"):
            call()
    assert files(scratch_vault / "concepts") == notes
    assert {path: path.stat().st_mtime_ns for path in away.rglob("*")} == before


def test_reconcile_writes_no_record_through_a_link_out_of_the_vault(scratch_vault, tmp_path):
    away = link_away(scratch_vault, tmp_path, ".all41n14lla/erasures")
    waiting = {"index_scrubbed": False, "remaining_after_rescan": 0, "deleted": [{"id": "gone"}]}
    (away / "erasures/a.json").write_text(json.dumps(waiting))
    result = run(scratch_vault, "reconcile")
    assert result.exit_code == 1 and "leads out of the vault" in " ".join(result.output.split())
    assert [path.name for path in (away / "erasures").iterdir()] == ["a.json"]


def test_a_link_that_stays_in_the_vault_is_fine(scratch_vault):
    saved = server.remember("concept", "words")
    (scratch_vault / "proof").mkdir()
    (scratch_vault / ".all41n14lla/erasures").symlink_to(scratch_vault / "proof")
    assert server.forget(saved["id"])["deleted"] is True
    assert len(list((scratch_vault / "proof").glob("*.json"))) == 1


@pytest.mark.parametrize("how", ["id", "source", "server"])
@pytest.mark.parametrize("what", ["link to itself", "link to a file", "link to nothing", "file",
                                  pytest.param("read-only folder", marks=not_as_root)])
def test_forget_deletes_nothing_when_no_receipt_can_be_written(scratch_vault, what, how):
    saved = server.remember("concept", "words")
    place = scratch_vault / ".all41n14lla/erasures"
    if what == "file":
        place.write_text("x")
    elif what == "read-only folder":
        place.mkdir(mode=0o500)
    else:
        target = {"link to itself": place, "link to a file": scratch_vault / "file", "link to nothing": scratch_vault / "no"}
        (scratch_vault / "file").write_text("")
        place.symlink_to(target[what])
    before = files(scratch_vault)
    finished, said = forget(scratch_vault, "--source=mcp" if how == "source" else saved["id"], how != "server")
    assert finished is False and "No receipt can be written" in said and "Nothing was deleted" in said
    assert files(scratch_vault) == before and row(scratch_vault, saved["id"])


# ── what a receipt says ──────────────────────────────────────────────────────
def forget(vault, ident, cli):
    """(finished, what was said)"""
    if cli:
        result = run(vault, "forget", ident, "-y")
        assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
        return result.exit_code == 0, " ".join(result.output.split())
    answer = server.forget(ident)
    return answer["deleted"], answer["reason"]


def test_a_receipt_names_every_file_that_went(scratch_vault):
    saved = server.remember("concept", "words")
    copy = scratch_vault / "archive/copy.md"
    copy.parent.mkdir()
    copy.write_bytes(Path(saved["path"]).read_bytes())
    assert server.forget(saved["id"])["deleted"]
    receipt, = receipts(scratch_vault)
    assert {entry["path"] for entry in receipt["deleted"]} == {saved["path"], str(copy)}


@not_as_root
@pytest.mark.parametrize("cli", [False, True])
@pytest.mark.parametrize("what", ["file", "folder", "folder that lists names only"])
def test_a_place_that_cannot_be_read_may_hold_a_copy(scratch_vault, what, cli):
    saved = server.remember("concept", "words")
    copy = scratch_vault / "archive/copy.md"
    copy.parent.mkdir()
    copy.write_bytes(Path(saved["path"]).read_bytes())
    place = copy if what == "file" else copy.parent
    place.chmod(0o400 if "names" in what else 0)
    try:
        finished, said = forget(scratch_vault, saved["id"], cli)
    finally:
        place.chmod(0o700)
    assert finished is False and "cannot be read" in said and place.name in said
    receipt, = receipts(scratch_vault)
    assert receipt["unread"] == [str(place)]
    assert receipt["count"] == 1 and copy.exists() and not Path(saved["path"]).exists()


@not_as_root
@pytest.mark.parametrize("cli", [False, True])
def test_a_note_without_a_file_while_something_cannot_be_read(scratch_vault, cli):
    saved = server.remember("concept", "words")
    place = scratch_vault / "archive"
    place.mkdir()
    Path(saved["path"]).rename(place / "moved.md")
    place.chmod(0)
    try:
        finished, said = forget(scratch_vault, saved["id"], cli)
        assert finished is False and "cannot be read" in said
        if cli:
            result = run(scratch_vault, "forget", "--source", "mcp", "-y")
            assert result.exit_code == 1 and str(place) in "".join(result.output.split())
    finally:
        place.chmod(0o700)


@pytest.mark.parametrize("cli", [False, True])
def test_a_file_too_large_to_read_may_hold_a_copy(scratch_vault, cli):
    saved = server.remember("concept", "words")
    (scratch_vault / "export.md").write_text("x" * (5 * 1024 * 1024 + 1))
    finished, said = forget(scratch_vault, saved["id"], cli)
    assert finished is False and "export.md" in said


@pytest.mark.parametrize("cli", [False, True])
def test_a_broken_copy_is_a_copy_that_is_left(scratch_vault, cli):
    saved, other = (server.remember("concept", word) for word in ("words", "more"))
    copy = scratch_vault / "archive/copy.md"
    copy.parent.mkdir()
    copy.write_text(BROKEN.format(saved["id"]))
    (scratch_vault / "archive/stray.md").write_text(BROKEN.format("another"))
    (scratch_vault / "README.md").write_text("# not a note\n")
    finished, said = forget(scratch_vault, saved["id"], cli)
    assert finished is False and "1 remain" in said and "copy.md" in said and "stray.md" not in said
    receipt, = receipts(scratch_vault)
    assert receipt["remaining_after_rescan"] == 1 and receipt["remaining"] == [str(copy)]
    assert forget(scratch_vault, other["id"], cli)[0] is True


@pytest.mark.parametrize("cli", [False, True])
def test_a_page_that_only_mentions_the_id_is_no_copy(scratch_vault, cli):
    saved, gone = (server.remember("concept", word)["id"] for word in ("words", "more"))
    for name, front in (("INDEX.md", ""), ("titled.md", "---\ntitle: my notes\n---\n"), ("broken.md", "---\nx: [\n---\n")):
        (scratch_vault / name).write_text(f"{front}# My notes\n\n- [[{saved}]] about words, see {gone}\nid of it: {saved}\n")
    assert forget(scratch_vault, saved, cli)[0] is True
    assert receipts(scratch_vault)[0]["remaining_after_rescan"] == 0
    (scratch_vault / f"concepts/{gone}.md").unlink()
    finished, said = forget(scratch_vault, gone, cli)
    assert finished is True and "already gone" in said and len(receipts(scratch_vault)) == 1


@pytest.mark.parametrize("text, counts", [
    ("---\ntype: concept\nid: {}\n", True),
    ("\ufeff---\r\nid: '{}'\r\nx: [\r\n---\r\n", True),
    ("---\rid: {}\rx: [\r---\r", True),
    ("---\n{{type: concept, id: {}, x: [\n---\n", True),
    ('{{\n  "id": "{}",\n', True),
    ("---\nid:\n  {}\nx: [\n---\n", True),
    ("---\nid: {}-old\nx: [\n---\n", False),
    ("---\nid: {}x\nx: [\n---\n", False),
    ("---\nid: old-{}\nx: [\n---\n", False),
    # Not a plain id field, and the rest cannot be read: it may be a copy.
    ("---\ngrid: {}\nx: [\n---\n", "maybe"),
    ("---\nid: !!str {}\nx: [\n---\n", "maybe"),
    ("---\nid: &a {}\nx: [\n---\n", "maybe"),
    ("---\nid: >-\n  {}\nx: [\n---\n", "maybe"),
    ("---\nid: # mine\n  {}\nx: [\n---\n", "maybe"),
    ("---\nid {}\n---\n", "maybe"),
    ("\ufeff---\nid: !!str {}\nx: [\n---\n", "maybe"),
    ("---\nid: !!str {}\ntype: concept\n", "maybe"),
    ("---\nid: {}\ntitle: \udcff\n---\n", True),
    ("---\nx: *y\nlinks: [{}]\n---\n", "maybe"),
    # An escape can spell any id.
    ('---\nid: "\\x41"\nx: [\n---\n', "maybe"),
    ('{{\n"id": "\\u0041", x: [\n}}\n', "maybe"),
    ('---\ntitle: "one \\\n  two"\nx: [\n---\n', "maybe"),
    ('---\ntitle: "one\\ttwo"\nx: [\n---\n', False),
    ('---\ntitle: "\\x41"\n---\n', False),
    # With a zero byte in it.
    ('---\nid: "\\x41"\0\nx: [\n---\n', "maybe"),
    ("text\0type: concept\0id: {}\0---\0", True),
    ("the rest of an old lineid: {}\0type: concept\0", "maybe"),
    ("the rest of an old lineid: {}-old\0type: concept\0", False),
    ("see {}\0id: other\0", False),
    ("---\ntitle: one\nx: [\n---\n\\x41\0", False),
    # Front matter that can be read says itself which note it is.
    ("---\nid: !!str '{}'\n---\n", True),
    ("---\nid: >-\n  {}\ntype: gone\n---\n", True),
    ("---\ntitle: page\nup: '{0}'\n---\nid: {0}\n", False),
    ("---\n---\nid: {}\n", True),
    ("{0}\n\nsee {0}\n", False),
])
@pytest.mark.parametrize("ident", ["a.c.e.g.i", "note (1+ *[x", "back\\slash"])
def test_what_counts_as_a_broken_copy(scratch_vault, ident, text, counts):
    note = MemoryNode(type=NodeType.CONCEPT, content="x", id=ident, source="mcp")
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    (scratch_vault / "copy.md").write_bytes(text.format(ident).encode(errors="surrogateescape"))
    (scratch_vault / "other.md").write_text(BROKEN.format("abcdefghi"))  # what "a.c.e.g.i" finds as a pattern
    answer = server.forget(ident)
    receipt, = receipts(scratch_vault)
    copy = [str(scratch_vault / "copy.md")]
    assert answer["deleted"] is (counts is False), answer
    assert receipt["remaining"] == (copy if counts is True else []) and receipt["remaining_after_rescan"] == (counts is True)
    assert receipt["unread"] == (copy if counts == "maybe" else [])


@pytest.mark.parametrize("front, counts", [
    ("id: other-note\nsource: notes/a.md\nx: [", True),
    ("source: 'notes/a.md'\n", True),
    ("source: !!str notes/a.md\n", True),
    ("source: notes/b.md\nx: [", False),
    ("title: page\nx: 1", False),
    ("title: page\nx: [", False),
    # Not a plain source field, and the rest cannot be read: it may be from there.
    ("source: !!str notes/a.md\nx: [", "maybe"),
    ("source: &a notes/a.md\nx: [", "maybe"),
    ("source: notes/a.md # mine\nx: [", "maybe"),
    ("source: >-\n  notes/a.md\nx: [", "maybe"),
    ("{title: page, source: notes/a.md, x: 1", "maybe"),
    ("resource: notes/a.md\nx: [", "maybe"),
    ('{"source": "notes\\/a.md", x: [', "maybe"),
    ('source: "notes\\x2fa.md"\nx: [', "maybe"),
    ('{"source": "notes\\u002fa.md", x: [', "maybe"),
    ('source: "notes/\\\n  a.md"\nx: [', "maybe"),
])
def test_a_broken_note_of_the_source_is_named(scratch_vault, front, counts):
    broken = scratch_vault / "concepts/broken.md"
    broken.write_text(f"---\n{front}\n---\nsource: notes/a.md\n")
    result = run(scratch_vault, "forget", "--source", "notes/a.md", "--yes")
    assert result.exit_code == 1 and ("broken.md" in result.output.replace("\n", "")) is bool(counts), result.output
    MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md").write(scratch_vault / "concepts/a.md")
    result = run(scratch_vault, "forget", "--source", "notes/a.md", "--yes")
    receipt, = receipts(scratch_vault)
    assert receipt["count"] == 1 and result.exit_code == bool(counts)
    assert receipt["remaining"] == ([str(broken)] if counts is True else [])
    assert receipt["unread"] == ([str(broken)] if counts == "maybe" else [])


ALL = ["a", "b", "c", "d"]


@pytest.mark.parametrize("pattern, names", [
    ("notes", ["a", "b"]), (" notes/ ", ["a", "b"]), ("notes/*", ["a"]), ("notes/?.md", ["a"]), ("notes/[ab].md", ["a"]),
    ("sub (1+\\*.md", ["c"]), ("sub (1+\\a.md", ["c"]), ("notesXa.md", []), ("docs/x.txt", ["d"]),
    # Without a start to look for, any of them may be from there.
    ("*.md", ALL), ("?otes/a.md", ALL), ("[mn]otes/*", ALL), ("*", ALL),
])
def test_a_broken_note_of_a_pattern_is_named(scratch_vault, pattern, names):
    for name, source in zip(ALL, ("!!str notes/a.md", "!!str notes", '!!str "sub (1+\\\\a.md"', "!!str docs/x.txt"), strict=True):
        (scratch_vault / f"concepts/{name}.md").write_text(f"---\nsource: {source}\nx: [\n---\n")
    (scratch_vault / "page.md").write_text("No front matter. source: notes/a.md\n")
    unread = []
    assert find_by_source(scratch_vault, pattern, unread) == []
    assert sorted(path.stem for path in unread) == names


@pytest.mark.parametrize("field", ["id", "source"])
@pytest.mark.parametrize("by_source", [False, True])
def test_a_number_too_long_to_write_out_does_not_cost_the_receipt(scratch_vault, field, by_source):
    """Python refuses to turn it into text, and that came after the delete and before the receipt."""
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md")
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    (scratch_vault / "concepts/huge.md").write_text(f"---\n{field}: 0x{'f' * 4000}\ntype: concept\n---\nx\n")
    result = run(scratch_vault, "forget", *(["--source", "notes/a.md"] if by_source else [note.id]), "--yes")
    receipt, = receipts(scratch_vault)
    assert result.exit_code == 0 and receipt["count"] == 1 and not note.path.exists(), result.output


@pytest.mark.parametrize("name, counts", [
    ("copy.md~", True), ("copy.md.bak", True), ("copy.md.12", True), ("copy.MD", True), ("copy.Md.Old", True),
    ("#copy.md#", True), ("copy.md.~1~", True), ("copy.md.backup", True), (".copy.md.sb-1a2b-x", True), ("copy.md_old", True),
    ("copy.mdx", False), ("copy.md5", False), ("copy.txt", False), ("copymd~", False),
])
@pytest.mark.parametrize("by_source", [False, True])
def test_what_an_editor_left_of_a_note_is_named(scratch_vault, name, counts, by_source):
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md")
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    (scratch_vault / name).write_bytes(note.path.read_bytes())
    (scratch_vault / "link.md~").symlink_to(scratch_vault / name)
    result = run(scratch_vault, "forget", *(["--source", "notes/a.md"] if by_source else [note.id]), "--yes")
    receipt, = receipts(scratch_vault)
    assert receipt["remaining"] == ([str(scratch_vault / name)] if counts else []), result.output
    assert result.exit_code == counts and not note.path.exists() and (scratch_vault / name).exists()


@pytest.mark.parametrize("by_source", [False, True])
def test_the_swap_file_of_vim_is_a_copy_only_of_its_own_note(scratch_vault, by_source):
    """It has the lines of the note from the last to the first, each with a zero byte behind it."""
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md")
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    text = f"see {note.id} of notes/a.md\nrun it \\\n  --with \\x41"
    other = MemoryNode(type=NodeType.CONCEPT, content=text, source="notes/b.md", links=[note.id])
    other.write(scratch_vault / "concepts/b.md")
    for path in (note.path, other.path):
        lines = b"".join(line + b"\0" for line in reversed(path.read_bytes().split(b"\n")))
        path.with_name(f".{path.name}.swp").write_bytes(b"b0VIM 9.1" + bytes(40) + str(path).encode() + bytes(4000) + lines)
    result = run(scratch_vault, "forget", *(["--source", "notes/a.md"] if by_source else [note.id]), "--yes")
    receipt, = receipts(scratch_vault)
    swap = scratch_vault / "concepts/.a.md.swp"
    assert receipt["remaining"] == [str(swap)] and receipt["unread"] == [], result.output
    assert result.exit_code == 1 and not note.path.exists()
    found = run(scratch_vault, "forget", "--source", "notes/a.md", "--yes")  # nothing but the swap file is left of it
    assert found.exit_code == 1 and swap.name in found.output.replace("\n", ""), found.output


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
@pytest.mark.parametrize("by_source", [False, True])
@pytest.mark.parametrize("source", ["notes/a.md", "notes/\u0111\u01b0\u1ee3c.md"])
def test_a_copy_in_utf_16_or_32_is_a_copy(scratch_vault, encoding, by_source, source):
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source=source)
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    for name, ends in (("a.md.bak", "\n"), ("b.md", "\r\n")):
        (scratch_vault / name).write_bytes(note.path.read_text().replace("\n", ends).encode(encoding))
    (scratch_vault / "c.md").write_bytes(f"a page about {note.id} and {source}".encode(encoding))
    result = run(scratch_vault, "forget", *(["--source", source] if by_source else [note.id]), "--yes")
    receipt, = receipts(scratch_vault)
    assert receipt["remaining"] == [str(scratch_vault / name) for name in ("a.md.bak", "b.md")], result.output
    sure = not by_source or source.isascii()  # else a letter of it may have been read as another one
    assert receipt["unread"] == ([] if sure else [str(scratch_vault / "c.md")]) and result.exit_code == 1


@pytest.mark.parametrize("ends", ["\r\n", "\r"])
def test_a_copy_with_other_line_ends_is_a_copy(scratch_vault, ends):
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md")
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    copy = scratch_vault / "a.md.bak"
    copy.write_bytes(note.path.read_text().replace("\n", ends).encode())
    result = run(scratch_vault, "forget", note.id, "--yes")
    receipt, = receipts(scratch_vault)
    assert receipt["remaining"] == [str(copy)] and result.exit_code == 1, result.output


OLD_NOTE = "---\nid: {id}\ntype: concept\nsource: {source}\n---\ncaf\u00e9\n"
OLD_BROKEN = OLD_NOTE.replace("type:", "[:")
OLD_SWAP = "caf\u00e9\0---\0source: {source}\0type: concept\0id: {id}\0---\0"


@pytest.mark.parametrize("encoding, left, wanted, its_own, code", [
    ("cp1252", OLD_NOTE, "notes-caf\u00e9", "th\u00e9", 1), ("cp1252", OLD_BROKEN, "notes-caf\u00e9", "th\u00e9", 1),
    ("cp1252", OLD_SWAP, "notes-caf\u00e9", "tea", 1), ("utf-8", OLD_SWAP, "notes-caf\u00e9", "tea", 1),
    ("utf-16", OLD_NOTE, "notes-caf\u00e9", "tea", 1), ("utf-32-be", OLD_NOTE, "notes-caf\u00e9", "tea", 1),
    ("cp1252", OLD_NOTE, "notes-caf\u00e9", "tea", 0), ("cp1252", OLD_BROKEN, "notes-caf\u00e9", "tea", 0),
    ("cp1252", OLD_NOTE, "notes-cafe", "th\u00e9", 0), ("cp1252", OLD_BROKEN, "notes-cafe", "th\u00e9", 0),
    ("cp1252", OLD_SWAP, "notes-cafe", "th\u00e9", 0),
    ("utf-8", OLD_NOTE, "notes-caf\u00e9", "th\u00e9", 0), ("utf-8", OLD_BROKEN, "notes-caf\u00e9", "th\u00e9", 0),
    ("utf-8", OLD_SWAP, "notes-cafe", "th\u00e9", 0),
    ("utf-16", OLD_NOTE, "notes-cafe", "th\u00e9", 0), ("utf-32-be", OLD_NOTE, "notes-cafe", "th\u00e9", 0),
])
@pytest.mark.parametrize("by_source", [False, True])
def test_letters_that_an_older_encoding_loses_may_be_the_ones(
    scratch_vault, encoding, left, wanted, its_own, code, by_source
):
    """Nothing tells which encoding it was, or that a file with zero bytes is read as what it is. So the receipt names it,
    but only when the id or the source has such letters."""
    note = MemoryNode(type=NodeType.CONCEPT, content="x", **{"source" if by_source else "id": wanted})
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    old = scratch_vault / "b.md.bak"
    old.write_bytes(left.format(id=its_own, source=its_own).encode(encoding))
    result = run(scratch_vault, "forget", *(["--source", wanted] if by_source else [wanted]), "--yes")
    receipt, = receipts(scratch_vault)
    assert (receipt["unread"], receipt["remaining"], result.exit_code) == ([str(old)] if code else [], [], code), result.output


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-16", "utf-32-le", "utf-32-be"])
@pytest.mark.parametrize("ident, source, said", [
    ("notes-plain", "notes/a.md", "plain words "), ("\u0437\u0430\u043c\u0435\u0442\u043a\u0430-\u0434\u0432\u0430", "\u0437\u0430\u043c\u0435\u0442\u043a\u0438/\u0430.md", "\u044d\u0442\u043e "),
])
@pytest.mark.parametrize("damage", [
    lambda start, rest: start + rest,
    lambda start, rest: start + rest + b"\0",  # half a letter more at the end
    lambda start, rest: start + rest[:-41],  # cut off, and from here on each letter may read as another one
])
@pytest.mark.parametrize("by_source", [False, True])
def test_a_damaged_copy_in_utf_16_or_32_is_a_copy(scratch_vault, encoding, ident, source, said, damage, by_source):
    note = MemoryNode(id=ident, type=NodeType.CONCEPT, content=said * 40, source=source)
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    text = f"---\nid: {ident}\nsource: {source}\ntype: concept\n---\n"
    copy = scratch_vault / "a.md.bak"
    copy.write_bytes(damage(text.encode(encoding), (said * 40).encode(encoding)))
    result = run(scratch_vault, "forget", *(["--source", source] if by_source else [ident]), "--yes")
    receipt, = receipts(scratch_vault)
    assert receipt["remaining"] == [str(copy)] and result.exit_code == 1, result.output


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
@pytest.mark.parametrize("by_source", [False, True])
@pytest.mark.parametrize("lost", ["a zero byte inside the name", "the first two bytes"])
def test_a_copy_that_lost_bytes_is_a_copy(scratch_vault, encoding, by_source, lost):
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md")
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    name = note.source if by_source else note.id
    data = note.path.read_text().encode(encoding)
    gap = data.index(b"\0", data.index(name.encode(encoding)) + 9)
    copy = scratch_vault / "a.md.bak"
    copy.write_bytes(data[2:] if lost == "the first two bytes" else data[:gap] + data[gap + 1:])
    result = run(scratch_vault, "forget", *(["--source", name] if by_source else [name]), "--yes")
    receipt, = receipts(scratch_vault)
    assert receipt["remaining"] == [str(copy)] and result.exit_code == 1, result.output


def test_the_rest_of_an_old_line_before_the_source_may_be_a_copy(scratch_vault):
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md")
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    for name, source in (("a", "notes/a.md"), ("b", "notes/b.md")):
        (scratch_vault / f".{name}.md.swp").write_bytes(f"b0VIM\0restsource: {source}\0id: other\0".encode())
    assert run(scratch_vault, "forget", "--source", "notes/*.md", "--yes").exit_code == 1
    receipt, = receipts(scratch_vault)
    assert receipt["unread"] == [str(scratch_vault / name) for name in (".a.md.swp", ".b.md.swp")]
    note.write(scratch_vault / "concepts/a.md")
    index(scratch_vault, note)
    assert run(scratch_vault, "forget", "--source", "notes/a.md", "--yes").exit_code == 1
    assert receipts(scratch_vault)[-1]["unread"] == [str(scratch_vault / ".a.md.swp")]


@pytest.mark.parametrize("source", ["sub\\a.md", "C:\\x\\a.md", "a/b.md", 'a<b>|"c?*', "\u202egnp"])
def test_a_receipt_has_a_name_that_every_system_takes(scratch_vault, source):
    """On Windows the write failed after the delete, so there was no receipt."""
    note = MemoryNode(type=NodeType.CONCEPT, content="x", source=source)
    note.write(scratch_vault / "concepts/a.md")
    receipt = erase(scratch_vault, [note], source=source)
    assert receipt.count == 1 and re.fullmatch(r"[\w.+-]+\.json", Path(receipt.path).name)


@not_as_root
def test_a_broken_file_that_cannot_be_read_again_may_be_a_copy(tmp_path):
    locked, gone, folder = tmp_path / "locked.md", tmp_path / "gone.md", tmp_path / "folder.md"
    locked.write_text("x")
    locked.chmod(0)
    folder.mkdir()
    assert _broken_copies([locked, gone, folder], {"some-long-id"}) == ([], [locked])


def test_an_alias_in_a_file_that_is_no_note_is_not_followed():
    """Aliases of aliases make a small file huge."""
    assert front_matter("---\nid: &a x\nb: *a\n---\n") == ("\nid: &a x\nb: *a\n", None)
    assert front_matter(f"---\nid: {'[' * 21}{']' * 21}\n---\n")[1] is None
    assert front_matter("---\nid: 0\nb: y\n---\n")[1] == {"id": "0", "source": ""}


@pytest.mark.parametrize("odd", [{"id": "bad-\ud800-id"}, {"tags": ["\ud800"]}, {"source_hash": "\ud800"}])
def test_half_a_character_in_a_note_stops_nothing(scratch_vault, odd):
    """JSON front matter can spell one that no index takes. Such a file is no note."""
    fields = json.dumps({"id": "an-id-of-mine", "type": "concept", "source": "notes/a.md", **odd})
    (scratch_vault / "concepts/bad.md").write_text(f"{{\n{fields[1:-1]}\n}}\nx\n")
    good = MemoryNode(type=NodeType.CONCEPT, content="x", source="notes/a.md")
    good.write(scratch_vault / "concepts/good.md")
    result = run(scratch_vault, "reconcile")
    assert result.exit_code == 0 and row(scratch_vault, good.id), result.output
    result = run(scratch_vault, "forget", "--source", "notes/a.md", "--yes")
    receipt, = receipts(scratch_vault)
    assert not good.path.exists() and receipt["count"] == 1 and "bad.md" in receipt["remaining"][0], result.output


def test_a_file_name_that_is_no_text_stops_nothing(scratch_vault, monkeypatch):
    """Linux takes any bytes as a name. The index does not."""
    read = MemoryNode.from_file.__func__

    def named(cls, path):
        node = read(cls, path)
        node.path = Path(f"{path}\udcff") if path.name == "a.md" else path
        return node

    for name in "ab":
        MemoryNode(type=NodeType.CONCEPT, content="x", id=f"note-number-{name}").write(scratch_vault / f"concepts/{name}.md")
    monkeypatch.setattr(MemoryNode, "from_file", classmethod(named))
    with Storage(default_db_path(scratch_vault)) as db:
        assert db.reconcile(scratch_vault) == (1, 0)


@pytest.mark.parametrize("cli", [False, True])
def test_a_broken_copy_when_the_file_of_the_note_is_gone(scratch_vault, cli):
    saved = server.remember("concept", "words")
    Path(saved["path"]).unlink()
    (scratch_vault / "copy.md").write_text(BROKEN.format(saved["id"]))
    finished, said = forget(scratch_vault, saved["id"], cli)
    assert finished is False and "1 remain" in said and "copy.md" in said
    assert receipts(scratch_vault)[0]["remaining"] == [str(scratch_vault / "copy.md")]


def test_the_search_in_broken_files_is_quick(tmp_path):
    """In another process: a slow pattern holds the whole interpreter, so no thread could stop it."""
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from all41n14lla.erase import _broken_copies\n"
        "path = Path(sys.argv[1])\n"
        "for piece in ('\\n', ' ', ':', '{', ',', 'id', 'id:', 'id ', '\\nid:\\'', '{ '):\n"
        "    for start in ('', '---\\n', '{\\n'):\n"
        "        path.write_text(start + piece * (1_000_000 // len(piece)))\n"
        "        assert _broken_copies([path], {'some-long-id'}, 'notes/a.md') == ([], [])\n"
    )
    subprocess.run([sys.executable, "-c", script, str(tmp_path / "a.md")], timeout=20, check=True)


@pytest.mark.parametrize("cli", [False, True])
def test_a_file_that_cannot_be_deleted_is_named(scratch_vault, monkeypatch, cli):
    saved = server.remember("concept", "words")

    def stuck(self, *args, **kwargs):
        raise PermissionError("stuck")

    monkeypatch.setattr(Path, "unlink", stuck)
    finished, said = forget(scratch_vault, saved["id"], cli)
    assert finished is False and saved["path"] in said.replace(" ", "")
    assert receipts(scratch_vault)[0]["remaining"] == [saved["path"]]


def test_a_note_of_the_source_that_comes_during_the_erasure_is_counted(scratch_vault, monkeypatch):
    server.remember("concept", "words")
    late = MemoryNode(type=NodeType.CONCEPT, content="late", source="mcp")
    unlink = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda self, **more: (late.write(scratch_vault / "a/late.md"), unlink(self, **more))[1])
    finished, said = forget(scratch_vault, "--source=mcp", True)
    assert finished is False and "1 remain" in said
    assert receipts(scratch_vault)[0]["remaining"] == [str(late.path)]


def test_a_file_that_goes_away_during_the_scan_is_not_unread(scratch_vault):
    from all41n14lla.erase import iter_nodes

    for word in ("one", "two"):
        server.remember("concept", word)
    unread = []
    scan = iter_nodes(scratch_vault, unread)
    first = next(scan)
    for path in (scratch_vault / "concepts").glob("*.md"):
        if path != first.path:
            path.unlink()
    assert list(scan) == [] and unread == []


@pytest.mark.parametrize("how", ["id", "source", "server"])
@pytest.mark.parametrize("what", ["first page", "second page", "link to itself", "check fails"])
def test_nothing_is_deleted_when_the_index_cannot_be_opened(scratch_vault, monkeypatch, what, how):
    saved = server.remember("concept", "words")
    db = default_db_path(scratch_vault)
    if what == "link to itself":
        db.unlink()
        db.symlink_to(db)
    elif what == "check fails":
        failing_index(monkeypatch, "BEGIN IMMEDIATE", sqlite3.DatabaseError("database disk image is malformed"))
    else:
        with db.open("r+b") as file:
            file.seek(0 if what == "first page" else 4096)
            file.write(b"\xff" * 100)
    finished, said = forget(scratch_vault, "--source=mcp" if how == "source" else saved["id"], how != "server")
    assert finished is False and "Nothing was deleted" in said and "because" in said, said
    assert Path(saved["path"]).exists() and receipts(scratch_vault) == []


def failing_index(monkeypatch, words, error):
    """An index where every statement with *words* in it fails."""
    class Failing(sqlite3.Connection):
        def execute(self, sql, *args):
            if words in sql:
                raise error
            return super().execute(sql, *args)

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda path: connect(path, factory=Failing))


@pytest.mark.parametrize("words", ["optimize", "wal_checkpoint", "DELETE FROM nodes "])
@pytest.mark.parametrize("cli", [False, True])
def test_a_damaged_index_still_gets_a_receipt(scratch_vault, monkeypatch, cli, words):
    saved = server.remember("concept", "words")
    with monkeypatch.context() as patch:
        failing_index(patch, words, sqlite3.DatabaseError("database disk image is malformed"))
        finished, said = forget(scratch_vault, saved["id"], cli)
        assert finished is False and "malformed" in said and "remain" not in said
        result = run(scratch_vault, "reconcile")
        assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.exception
    receipt, = receipts(scratch_vault)
    assert receipt["index_scrubbed"] is False and "malformed" in receipt["scrub_problem"]
    assert receipt["count"] == 1 and not Path(saved["path"]).exists()
    assert run(scratch_vault, "reconcile").exit_code == 0  # repaired, so it can be settled
    assert len(receipts(scratch_vault)) == 2 and row(scratch_vault, saved["id"]) is None


@pytest.mark.parametrize("cli", [False, True])
def test_a_damaged_index_when_the_file_was_gone(scratch_vault, monkeypatch, cli):
    saved = server.remember("concept", "words")
    Path(saved["path"]).unlink()
    failing_index(monkeypatch, "optimize", sqlite3.DatabaseError("database disk image is malformed"))
    finished, said = forget(scratch_vault, saved["id"], cli)
    assert finished is False and "malformed" in said


def test_a_receipt_with_an_unread_place_is_not_settled(scratch_vault):
    folder = scratch_vault / ".all41n14lla/erasures"
    folder.mkdir()
    waiting = {"index_scrubbed": False, "remaining_after_rescan": 0, "deleted": [{"id": "gone"}]}
    (folder / "a.json").write_text(json.dumps({**waiting, "unread": ["archive"]}))
    (folder / "b.json").write_text(json.dumps({**waiting, "unread": []}))
    assert run(scratch_vault, "reconcile").exit_code == 0
    record, = folder.glob("*-reconcile.json")
    assert json.loads(record.read_text())["settles"] == ["b.json"]


@pytest.mark.parametrize("cli", [False, True])
def test_nothing_is_deleted_when_the_index_cannot_be_changed(scratch_vault, monkeypatch, cli):
    saved = server.remember("concept", "words")
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda path: connect(path, timeout=0.05))
    writer = connect(default_db_path(scratch_vault))
    writer.execute("BEGIN IMMEDIATE")
    finished, said = forget(scratch_vault, saved["id"], cli)
    writer.close()
    assert finished is False and "Nothing was deleted" in said and "another program" in said
    assert Path(saved["path"]).exists() and receipts(scratch_vault) == []


@pytest.mark.parametrize("cli", [False, True])
def test_both_reasons_are_named(scratch_vault, monkeypatch, cli):
    saved = server.remember("concept", "words")
    (scratch_vault / "copy.md").write_text(BROKEN.format(saved["id"]))
    failing_index(monkeypatch, "optimize", sqlite3.OperationalError("database or disk is full"))
    finished, said = forget(scratch_vault, saved["id"], cli)
    assert finished is False and "1 remain" in said and "disk is full" in said and "memory is deleted" not in said


# ── a watcher that is late ───────────────────────────────────────────────────
@pytest.mark.parametrize("cli", [False, True])
def test_a_watcher_between_the_steps_does_not_bring_the_note_back(scratch_vault, monkeypatch, cli):
    from all41n14lla.watcher import VaultEventHandler

    saved = server.remember("concept", "uniqueforgottenterm")
    unlink = Path.unlink

    def late(self, *args, **kwargs):
        if str(self) == saved["path"]:
            VaultEventHandler(scratch_vault)._upsert(self)
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", late)
    assert forget(scratch_vault, saved["id"], cli)[0] is True
    assert row(scratch_vault, saved["id"]) is None
    assert b"uniqueforgottenterm" not in default_db_path(scratch_vault).read_bytes()


@pytest.mark.parametrize("cli", [False, True])
def test_a_note_that_is_back_in_the_index_is_counted(scratch_vault, monkeypatch, cli):
    saved = server.remember("concept", "words")
    node = MemoryNode.from_file(Path(saved["path"]))
    finish = Storage.finish_erasure
    monkeypatch.setattr(Storage, "finish_erasure", lambda self: (finish(self), self.upsert_node(node))[0])
    finished, said = forget(scratch_vault, saved["id"], cli)
    assert finished is False and "1 remain" in said and "index entry" in said
    assert receipts(scratch_vault)[0]["remaining_after_rescan"] == 1


def test_the_watcher_does_not_index_a_note_that_went_while_it_read(scratch_vault, monkeypatch):
    from all41n14lla.watcher import VaultEventHandler

    saved = server.remember("concept", "words")
    server.forget(saved["id"])
    node = MemoryNode(type=NodeType.CONCEPT, content="words", path=Path(saved["path"]))
    monkeypatch.setattr(MemoryNode, "from_file", lambda path: node)
    VaultEventHandler(scratch_vault)._upsert(node.path)
    assert row(scratch_vault, node.id) is None


# ── what forget --source asks about ──────────────────────────────────────────
def test_the_question_names_every_note_that_goes(scratch_vault):
    """A forget deletes by id, so a note of the owner with the id of one from the source goes too. The question did not say so."""
    note = MemoryNode(type=NodeType.CONCEPT, content="from the export", source="notes/a.md")
    note.write(scratch_vault / "concepts" / f"{note.id}.md")
    own = scratch_vault / "constraints/own.md"
    own.parent.mkdir(exist_ok=True)
    MemoryNode(id=note.id, type=NodeType.CONSTRAINT, content="Never sign for me").write(own)
    before = files(scratch_vault)

    said = run(scratch_vault, "forget", "--source", "notes/a.md", input="n\n")
    assert said.exit_code == 0 and files(scratch_vault) == before
    asked, _ = said.output.split("Erase them?")
    assert "Never sign for me" in asked and str(own) in asked and "they go too" in asked

    # --yes skips the question, so it may not decide about a rule nobody was asked about
    said = run(scratch_vault, "forget", "--source", "notes/a.md", "--yes")
    assert said.exit_code == 1 and "a rule of yours. Nothing was deleted" in said.output
    assert files(scratch_vault) == before

    said = run(scratch_vault, "forget", "--source", "notes/a.md", input="y\n")
    assert said.exit_code == 0 and not own.exists()
    receipt, = receipts(scratch_vault)
    assert {entry["path"] for entry in receipt["deleted"]} == set(map(str, before)) - {str(p) for p in before if p.exists()}


@pytest.mark.parametrize("kind,source", [(NodeType.CONCEPT, None), (NodeType.CONSTRAINT, "mcp")])
def test_a_copy_that_is_no_rule_of_yours_goes_without_a_second_question(scratch_vault, kind, source):
    note = MemoryNode(type=NodeType.CONCEPT, content="from the export", source="notes/a.md")
    note.write(scratch_vault / "concepts" / f"{note.id}.md")
    copy = scratch_vault / "archive/copy.md"
    copy.parent.mkdir()
    MemoryNode(id=note.id, type=kind, content="edited since", source=source).write(copy)
    said = run(scratch_vault, "forget", "--source", "notes/a.md", "--yes")
    assert said.exit_code == 0 and str(copy) in said.output and not copy.exists()


def note_and(vault, *others, kind=NodeType.CONCEPT, source="mcp", content="from the agent"):
    """An indexed note, and files with the same id. Each is a place, a type, a source and a text."""
    note = MemoryNode(type=kind, content=content, source=source)
    note.write(vault / f"{kind.value}s/a.md")
    index(vault, note)
    for where, other, whose, text in others:
        MemoryNode(id=note.id, type=other, content=text, source=whose).write(vault / where)
    return note


def notes(vault):
    return set(vault.rglob("*.md"))


def test_the_question_of_a_forget_by_id_names_every_file_that_goes(scratch_vault):
    note = note_and(scratch_vault, ("constraints/z.md", NodeType.CONSTRAINT, None, "Never sign"),
                    ("archive/copy.md", NodeType.CONCEPT, "mcp", "older"))
    before = files(scratch_vault)
    said = run(scratch_vault, "forget", note.id, input="n\n")
    assert said.exit_code == 0 and files(scratch_vault) == before
    asked, _ = said.output.split("Continue?")
    assert "they go too" in asked and "constraint" in asked and "Never sign" in asked and "older" in asked
    for path in (note.path, scratch_vault / "constraints/z.md", scratch_vault / "archive/copy.md"):
        assert asked.count(str(path)) == 1

    said = run(scratch_vault, "forget", note.id, "--yes")
    assert said.exit_code == 1 and "a rule of yours. Nothing was deleted" in said.output
    assert str(scratch_vault / "constraints/z.md") in said.output and files(scratch_vault) == before

    assert run(scratch_vault, "forget", note.id, input="y\n").exit_code == 0 and not notes(scratch_vault)


def test_a_note_alone_is_not_named_twice(scratch_vault):
    note = note_and(scratch_vault)
    said = run(scratch_vault, "forget", note.id, input="n\n").output
    assert "go too" not in said and said.count(str(note.path)) == 1


def test_a_note_indexed_under_another_name_of_the_vault_is_no_copy_of_itself(scratch_vault, tmp_path):
    (tmp_path / "other-name").symlink_to(scratch_vault)
    note = note_and(tmp_path / "other-name", kind=NodeType.CONSTRAINT, source=None)
    assert row(scratch_vault, note.id)["path"] == str(tmp_path / "other-name/constraints/a.md")
    assert "go too" not in run(scratch_vault, "forget", note.id, input="n\n").output
    said = run(scratch_vault, "forget", note.id, "--yes")
    assert said.exit_code == 0 and "go too" not in said.output and not notes(scratch_vault)


@pytest.mark.parametrize("text, stops", [("Never sign", False), ("Never pay", True)])
def test_yes_by_id_is_an_answer_for_the_rule_it_names_only(scratch_vault, text, stops):
    rule = note_and(scratch_vault, ("archive/copy.md", NodeType.CONSTRAINT, None, text), kind=NodeType.CONSTRAINT,
                    source=None, content="Never sign")
    said = run(scratch_vault, "forget", rule.id, "--yes")
    assert str(scratch_vault / "archive/copy.md") in said.output
    assert said.exit_code == int(stops) and bool(notes(scratch_vault)) is stops, said.output


@pytest.mark.parametrize("kind, source", [(NodeType.CONCEPT, None), (NodeType.CONSTRAINT, "mcp")])
def test_yes_by_id_names_a_copy_that_is_no_rule_of_yours(scratch_vault, kind, source):
    note = note_and(scratch_vault, ("archive/copy.md", kind, source, "older"))
    said = run(scratch_vault, "forget", note.id, "--yes")
    assert said.exit_code == 0 and str(scratch_vault / "archive/copy.md") in said.output and not notes(scratch_vault)


@pytest.mark.parametrize("kind, stops", [(NodeType.CONCEPT, True), (NodeType.CONSTRAINT, False)])
def test_yes_by_id_of_a_link_with_a_rule_of_yours_beside_it(scratch_vault, tmp_path, kind, stops):
    note = note_and(scratch_vault, ("archive/copy.md", NodeType.CONSTRAINT, None, "Never sign"), kind=kind, source=None,
                    content="Never sign")
    note.path.rename(tmp_path / "outside.md")
    note.path.symlink_to(tmp_path / "outside.md")
    copy = scratch_vault / "archive/copy.md"
    asked = run(scratch_vault, "forget", note.id, input="n\n").output
    assert asked.count(str(copy)) == 1, "the sentence on the link names it already"
    said = run(scratch_vault, "forget", note.id, "--yes")
    assert said.exit_code == int(stops) and copy.exists() is stops and said.output.count(str(copy)) == 1, said.output
    assert (tmp_path / "outside.md").exists()


@pytest.mark.parametrize("by_source", [False, True])
@pytest.mark.parametrize("where", ["constraints/late.md", "archive/late.md"])
def test_nothing_goes_that_was_not_in_the_question(scratch_vault, monkeypatch, where, by_source):
    note = note_and(scratch_vault, ("archive/copy.md", NodeType.CONCEPT, None, "older"), source="notes/a.md")
    late = MemoryNode(id=note.id, type=NodeType.CONSTRAINT, content="Never sign")

    def answer(question):
        late.write(scratch_vault / where)
        return True

    monkeypatch.setattr("all41n14lla.cli.typer.confirm", answer)
    args = ["forget", "--source", "notes/a.md"] if by_source else ["forget", note.id]
    said = run(scratch_vault, *args)
    assert said.exit_code == 1 and "Nothing was deleted" in said.output
    after = said.output.split("not in the question")[1]
    assert str(late.path) in after and "Never sign" in after and "copy.md" not in after
    assert len(notes(scratch_vault)) == 3 and receipts(scratch_vault) == [] and row(scratch_vault, note.id)
    assert run(scratch_vault, *args).exit_code == 0 and not notes(scratch_vault), "asked again, with all of them named"


@pytest.mark.parametrize("where", ["outside", "nowhere", "in the vault"])
def test_a_link_with_the_same_id_is_named_before_the_delete(scratch_vault, tmp_path, where):
    rule = MemoryNode(type=NodeType.CONSTRAINT, content="Never sign")
    rule.write(scratch_vault / "constraints/own.md")
    index(scratch_vault, rule)
    note = MemoryNode(id=rule.id, type=NodeType.CONCEPT, content="from the export", source="notes/a.md")
    note.write(scratch_vault / "concepts/a.md")
    away = tmp_path / "away.md"
    rule.path.rename(away)
    rule.path.symlink_to({"outside": away, "nowhere": tmp_path / "no.md", "in the vault": note.path}[where])

    asked, _ = run(scratch_vault, "forget", "--source", "notes/a.md", input="n\n").output.split("Erase them?")
    line, = (line for line in asked.splitlines() if str(rule.path) in line)
    assert "index entry goes" in line and ("the linked file stays" in line) is (where == "outside"), line
    assert ("leads to no file" in line) is (where == "nowhere")

    said = run(scratch_vault, "forget", "--source", "notes/a.md", "--yes")  # its file stays, so it does not stop this
    assert said.exit_code == 0 and str(rule.path) in said.output.split("Erased")[0], said.output
    assert away.exists() and not note.path.exists() and row(scratch_vault, rule.id) is None


RAW = "docs/no\u200btes.md"


@pytest.mark.parametrize("pattern", ["docs/notes.md", "docs/note?.md", "docs", RAW], ids=ascii)
def test_the_shown_name_finds_a_note_with_a_hidden_character_in_its_source(scratch_vault, pattern):
    """0.2.3 saved the name of a file as it was. Every list shows it without the character nobody can see."""
    note = note_and(scratch_vault, source=RAW)
    assert find_by_source(scratch_vault, "docs/other.md") == []
    said = run(scratch_vault, "forget", "--source", pattern, "-y")
    assert said.exit_code == 0 and "0 remain" in said.output and not note.path.exists(), said.output


def test_the_shown_name_finds_a_broken_note_too(scratch_vault):
    note_and(scratch_vault, source=RAW)
    broken = scratch_vault / "concepts/b.md"
    broken.write_text(f"---\nsource: {RAW}\nnot: [valid\n---\ntext\n", encoding="utf-8")
    said = run(scratch_vault, "forget", "--source", "docs/notes.md", "-y")
    assert said.exit_code == 1 and "1 remain" in said.output and str(broken) in said.output


@pytest.mark.parametrize("pattern", ["notes.md", RAW.split("/")[1]], ids=ascii)
def test_a_broken_note_with_its_source_on_the_next_line_is_never_called_gone(scratch_vault, pattern):
    raw = RAW.split("/")[1]
    note_and(scratch_vault, source=raw)
    broken = scratch_vault / "concepts/b.md"
    broken.write_text(f"---\nsource: >\n  {raw}\nnot: [valid\n---\ntext\n", encoding="utf-8")
    said = run(scratch_vault, "forget", "--source", pattern, "-y")
    assert said.exit_code == 1 and str(broken) in said.output, said.output


def test_a_broken_note_with_a_long_source_on_two_lines_is_never_called_gone(scratch_vault):
    source = "minutes of the meeting with the new owners about the kitchen and the price list of next year.txt"
    note_and(scratch_vault, source=source)
    broken = MemoryNode(type=NodeType.CONCEPT, content="another part", source=source)
    broken.write(scratch_vault / "concepts/b.md")
    written = broken.path.read_text(encoding="utf-8")
    assert source not in written, "YAML folds it"
    broken.path.write_text(written.replace("---\n", "---\n<<<<<<< HEAD\n", 1), encoding="utf-8")
    said = run(scratch_vault, "forget", "--source", source, "-y")
    assert said.exit_code == 1 and str(broken.path) in said.output, said.output


def test_a_source_can_be_forgotten_again(scratch_vault):
    """A receipt is named after its source, "...-notes.md.json". That is no copy an editor left."""
    for source, pattern in [("notes.md", "notes.md"), ("notes.md", "notes.md"), ("docs/a.md", "docs/a.md"), ("docs/b.txt", "docs")]:
        note = note_and(scratch_vault, source=source)
        said = run(scratch_vault, "forget", "--source", pattern, "-y")
        assert said.exit_code == 0 and " 0 remain" in said.output and not note.path.exists(), said.output
    again = run(scratch_vault, "forget", "--source", "notes.md", "-y")
    assert again.exit_code == 1 and "No memories carry" in again.output and "Not checked" not in again.output, again.output
    note = note_and(scratch_vault)
    ident, = {gone["id"] for gone in receipts(scratch_vault)[0]["deleted"]}
    MemoryNode(id=ident, type=NodeType.CONCEPT, content="the same id once more").write(note.path)
    index(scratch_vault, MemoryNode.from_file(note.path))
    assert run(scratch_vault, "forget", ident, "-y").exit_code == 0 and not note.path.exists()

    left = scratch_vault / ".all41n14lla/erasures/notes.md~"  # what an editor left stays a find, also in that folder
    left.write_text("---\nsource: notes.md\n---\ntext\n", encoding="utf-8")
    note_and(scratch_vault, source="notes.md")
    said = run(scratch_vault, "forget", "--source", "notes.md", "-y")
    assert said.exit_code == 1 and str(left) in said.output, said.output


@pytest.mark.parametrize("where, named", [
    (".all41n14lla/erasures", False), ("backup/.all41n14lla/erasures", False), ("backup/.all41n14lla/Erasures", False),
    ("concepts", True), ("erasures", True)])
def test_only_a_receipt_is_no_leftover(scratch_vault, where, named):
    note_and(scratch_vault, source="notes.md")
    left = scratch_vault / where / "x-notes.md.json"
    left.parent.mkdir(parents=True, exist_ok=True)
    left.write_text("---\nsource: notes.md\n---\ntext\n", encoding="utf-8")
    said = run(scratch_vault, "forget", "--source", "notes.md", "-y")
    assert (str(left) in said.output) is named and said.exit_code == int(named), said.output


@pytest.mark.parametrize("gone", ["no file", "a link outside", "a link to nothing"])
@pytest.mark.parametrize("text, stops", [("Never sign", False), ("Never pay", True)])
def test_yes_by_id_of_a_rule_without_its_file_spares_every_other_rule(scratch_vault, tmp_path, gone, text, stops):
    rule = note_and(scratch_vault, ("archive/copy.md", NodeType.CONSTRAINT, None, text), kind=NodeType.CONSTRAINT,
                    source=None, content="Never sign")
    copy = scratch_vault / "archive/copy.md"
    rule.path.rename(tmp_path / "away.md")
    if gone != "no file":
        rule.path.symlink_to(tmp_path / ("away.md" if gone == "a link outside" else "no.md"))
    said = run(scratch_vault, "forget", rule.id, "--yes")
    assert said.exit_code == int(stops) and copy.exists() is stops and str(copy) in said.output, said.output
    assert ("a rule of yours. Nothing was deleted" in said.output) is stops and bool(row(scratch_vault, rule.id)) is stops


def test_a_rule_of_the_agent_without_its_file_is_no_answer_for_yours(scratch_vault):
    rule = note_and(scratch_vault, ("archive/copy.md", NodeType.CONSTRAINT, None, "Never sign"), kind=NodeType.CONSTRAINT, content="Never sign")
    rule.path.unlink()
    said = run(scratch_vault, "forget", rule.id, "--yes")
    assert said.exit_code == 1 and len(notes(scratch_vault)) == 1, said.output


def test_blank_ends_do_not_make_a_rule_another_one(scratch_vault):
    rule = note_and(scratch_vault, kind=NodeType.CONSTRAINT, source=None, content="  Never sign \n")
    rule.path.rename(scratch_vault / "constraints/renamed.md")
    assert run(scratch_vault, "forget", rule.id, "--yes").exit_code == 0 and not notes(scratch_vault)


@pytest.mark.parametrize("second", ["concepts/b.md", "archive/a.md"])
def test_two_names_of_one_file_are_two_notes(scratch_vault, second):
    note = note_and(scratch_vault)
    (scratch_vault / "archive").mkdir(exist_ok=True)
    try:
        os.link(note.path, scratch_vault / second)
    except OSError:
        pytest.skip("no hard links here")
    asked = run(scratch_vault, "forget", note.id, input="n\n").output
    assert "they go too" in asked and str(scratch_vault / second) in asked


def test_a_file_renamed_only_in_letter_case_is_no_second_note(scratch_vault):
    note = note_and(scratch_vault)
    note.path.rename(note.path.with_name("A.md"))
    if not note.path.exists():
        pytest.skip("this disk tells letter case apart")
    asked = run(scratch_vault, "forget", note.id, input="n\n").output
    assert "go too" not in asked and "Aborted" in asked, asked


@pytest.mark.parametrize("how", [os.link, os.symlink], ids=["hard link", "link"])
def test_a_name_in_another_letter_case_is_two_where_the_disk_says_so(scratch_vault, how):
    rule = note_and(scratch_vault, kind=NodeType.CONSTRAINT, source=None, content="Never sign")
    other = rule.path.with_name("A.md")
    if other.exists():
        pytest.skip("this disk ignores letter case")
    rule.path.rename(other)
    how(other, rule.path)
    with Storage(default_db_path(scratch_vault)) as db:  # as if the agent had saved the small one
        db.conn.execute("UPDATE nodes SET type = 'concept', source = 'mcp'")
        db.conn.commit()
    asked = run(scratch_vault, "forget", rule.id, input="n\n").output
    assert str(other) in asked, asked


def test_an_accent_written_in_another_way_is_no_second_note(scratch_vault):
    note = note_and(scratch_vault)
    one, other = (scratch_vault / f"concepts/{unicodedata.normalize(form, 'café')}.md" for form in ("NFC", "NFD"))
    note.path.rename(one)
    if not other.exists():
        pytest.skip("this disk tells the two apart")
    note.path = other
    index(scratch_vault, note)
    asked = run(scratch_vault, "forget", note.id, input="n\n").output
    assert "go too" not in asked, asked


def test_yes_for_a_note_of_the_agent_is_no_answer_for_your_rule_with_the_same_words(scratch_vault):
    note = note_and(scratch_vault, ("archive/copy.md", NodeType.CONSTRAINT, None, "Never sign"), content="Never sign")
    said = run(scratch_vault, "forget", note.id, "--yes")
    assert said.exit_code == 1 and len(notes(scratch_vault)) == 2, said.output


@pytest.mark.skipif(os.name == "nt", reason="no line break in a name there")
def test_a_line_break_in_a_name_is_no_second_note(scratch_vault):
    note = note_and(scratch_vault, ("archive/a\n  concept    deadbeef  fake.md", NodeType.CONCEPT, None, "older"))
    asked = run(scratch_vault, "forget", note.id, input="n\n").output
    assert "fake.md" in asked and not any(line.startswith("  concept    deadbeef") for line in asked.splitlines())


def test_a_folder_in_another_letter_case_is_no_second_note(scratch_vault):
    note = note_and(scratch_vault)
    (scratch_vault / "concepts").rename(scratch_vault / "Concepts")
    if not note.path.exists():
        pytest.skip("this disk tells letter case apart")
    asked = run(scratch_vault, "forget", note.id, input="n\n").output
    assert "go too" not in asked and asked.count("/a.md") == 1


@pytest.mark.parametrize("by_source", [False, True])
def test_every_note_has_one_line_in_the_question(scratch_vault, by_source):
    fake = "one\n  concept    deadbeef  fake line"
    note = note_and(scratch_vault, ("archive/b.md", NodeType.CONCEPT, None, "\u200b" * 80 + "secret"),
                    ("archive/c.md", NodeType.CONCEPT, None, fake), source="notes/a.md", content=fake)
    args = ["--source", "notes/a.md"] if by_source else [note.id]
    asked = run(scratch_vault, "forget", *args, input="n\n").output.split("? [")[0].splitlines()
    assert not any(line.startswith("  concept    deadbeef") for line in asked)
    assert sum(line.startswith("  concept ") for line in asked) == (3 if by_source else 2)
    assert any("secret" in line and "b.md" in line for line in asked)
    assert any("fake line" in line and "c.md" in line for line in asked)


@pytest.mark.parametrize("extra", range(0, 80, 7))
def test_a_path_is_never_broken_over_two_lines(scratch_vault, extra):
    """Output of 80 columns cut a long path in the middle, so it could not be copied (seen on Linux only: the path there has another length)."""
    saved = server.remember("concept", "words")
    copy = scratch_vault / ("a" * (extra + 1)) / "copy.md"
    copy.parent.mkdir()
    copy.write_text(BROKEN.format(saved["id"]))
    assert str(copy) in run(scratch_vault, "forget", saved["id"], "-y").output
