"""What a note, a file name or a tool argument says is shown as it is: no markup, no control characters."""
import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from all41n14lla import cli, server
from all41n14lla.cli import app
from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.storage import Storage, default_db_path

ESC = "\x1b]52;c;ZXZpbA==\x07\x1b[8m\u202e\x9b8m"
NASTY = f"[/x] [red]seen[/red] {ESC}end"


@pytest.fixture
def run(scratch_vault, monkeypatch):
    monkeypatch.setattr(cli.console, "_width", 4000)

    def invoke(*args, vault=scratch_vault, **more):
        result = CliRunner().invoke(app, [*args, "--vault", str(vault)] if vault else list(args), **more)
        assert result.exception is None or isinstance(result.exception, SystemExit), (args, result.exception)
        assert not re.search("[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e]", result.output), (args, result.output)
        return result.output

    return invoke


def nasty_note(vault, kind=NodeType.CONCEPT, where="concepts"):
    node = MemoryNode(type=kind, content=f"{NASTY}\nline two", id=f"[/x]{ESC}12345678", tags=[NASTY], links=[NASTY],
                      source=NASTY)
    node.write(vault / where / f"[red]{ESC}.md")
    with Storage(default_db_path(vault)) as db:
        db.upsert_node(node)
    return node


SEEN = "[/x] [red]seen[/red] ]52;c;ZXZpbA==[8m8mend"


def test_a_note_is_shown_as_it_is(run, scratch_vault):
    node = nasty_note(scratch_vault)
    assert SEEN in run("recall", "seen")
    shown = run("inspect", node.id)
    assert shown.count(SEEN) == 2 and "line two" in shown and "[/x]]52;" in shown
    asked = run("forget", "--source", NASTY, input="n\n")
    assert asked.count(SEEN) == 2
    assert "[red]]52;" in run("forget", node.id, input="n\n")
    assert SEEN in run("forget", "--source", NASTY, "-y") and not node.path.exists()


def test_the_agents_words_are_shown_as_they_are(run, scratch_vault):
    """Only through the tools, as in the report."""
    saved = server.remember("concept", NASTY, tags=["[/x]"], links=["[/x]"])
    assert SEEN in run("recall", "seen")
    assert SEEN in run("inspect", saved["id"])
    assert SEEN in run("forget", "--source", "mcp", "-y")


def test_doctor_and_reconcile_show_names_as_they_are(run, scratch_vault, tmp_path):
    for i in range(21):
        MemoryNode(type=NodeType.CONSTRAINT, content="x", tags=[NASTY]).write(scratch_vault / f"constraints/{i}.md")
    MemoryNode(type=NodeType.CONSTRAINT, content="x", id=f"[/x]{ESC}").write(scratch_vault / "constraints/no-tags.md")
    broken = nasty_note(scratch_vault)
    (tmp_path / "real.md").write_text("x")
    (scratch_vault / f"concepts/[x]{ESC}.md").symlink_to(tmp_path / "real.md")
    run("reconcile")
    shown = run("doctor")
    assert "tag hotspot: '[/x] [red]seen[/red]" in shown and "First: [/x]]52" in shown and "First: concepts/[x]]52;" in shown
    broken.path.write_text("broken")
    assert "[red]]52;" in run("reconcile")
    assert "[red]]52;" in run("inspect", broken.id) and "[red]]52;" in run("forget", broken.id, "-y")


def test_neighbors_and_receipts_are_shown_as_they_are(run, scratch_vault, tmp_path):
    node = nasty_note(scratch_vault)
    other = server.remember("concept", "other")
    server.remember("episode", "x", links=[node.id, other["id"]])
    assert "[/x]]52" in run("inspect", other["id"]).split("Neighbors")[1]
    node.path.rename(tmp_path / "away.md")
    node.path.symlink_to(tmp_path / "away.md")
    assert "[/x]]52;" in run("forget", "--source", "nothing")
    assert "Link: " in run("forget", node.id, "-y")


def test_a_copy_that_is_left_is_named_as_it_is(run, scratch_vault):
    saved = server.remember("concept", "x")
    (scratch_vault / f"[x]{ESC}.md").write_text(f"---\nid: {saved['id']}\nx: [\n---\n")
    assert "[x]]52;" in run("forget", saved["id"], "-y")


def test_arguments_and_vault_names_are_shown_as_they_are(run, tmp_path):
    assert SEEN in run("recall", NASTY) + run("inspect", NASTY) + run("remember", NASTY, "x")
    assert "[/x]" in run("forget", "[/x]12345678") and "[/x]" in run("devour", "[/x]")
    vault = tmp_path / "[red]a[" / "b]"
    for command in (["evolve"], ["reconcile"], ["doctor"], ["remember", "concept", "x"]):
        assert "[red]a[/b]" in run(*command, vault=vault)
    assert "[red]a[/b]" in run("init", "--path", str(vault), "--name", NASTY, "--address", "a", "--tone", "b", vault=None)
    assert "[red]a[/b]" in run("init", "--path", str(vault), vault=None)
    assert "[red]a[/b]" in run("remember", "concept", "x", vault=vault)
    assert SEEN in run("persona", vault=vault)


def test_answers_from_a_file_are_shown_as_they_are(run, tmp_path):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"name": NASTY, "address": "a", "tone": "b", "north_star": "x"}))
    vault = tmp_path / "born"
    assert SEEN in run("reincarnate", "--path", str(vault), "--answers", str(answers), vault=None)
    assert Path(vault / "PERSONA.md").exists()


def test_nothing_but_the_helper_prints_what_it_is_given():
    """Markup with a value in it may only hold numbers and words of our own."""
    source = Path(cli.__file__).read_text()
    allowed = {
        "missing", "i", "total", "q.prompt", "q.hint", "a.files_read", "a.files_skipped", "a.already_devoured",
        "a.links_refused", "max_files", "len(written) - 1", "written[-1].id[:8]", "e.tier", "e.allowed", "e.until_next",
        "__version__", "sys.version.split()[0]", "mod", "len(constraints)", "len(ids)", "indexed", "removed",
        "wiring.BACKUP_SUFFIX", "len(a.candidates)",
    }
    calls = re.findall(r"(?:console\.print|Table)\((?!title=_cell)(.*?)\n?\s*\)\n", source, re.DOTALL)
    assert len(calls) > 30
    for call in calls:
        assert set(re.findall(r"\{([^{}]+)\}", call)) <= allowed, call
