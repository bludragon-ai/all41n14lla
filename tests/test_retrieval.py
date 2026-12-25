"""Tests for the type-aware retrieval policies — the constraint-floor guarantee.

These tests PROVE the README's retrieval contract:

- a tag-overlap constraint with a weak content match IS returned even at
  ``limit=1`` (the floor is exempt from the lexical cutoff)
- a non-constraint with the same weak match is NOT rescued
- a constraint with no tag overlap is NOT floor-surfaced (the disclosed
  precondition)
- the owner's rules that match by words are not lost behind the limit
- decay orders two same-relevance episodes by age (30-day half-life)
- patterns decay moderately — an old pattern outranks an equally old episode
- floor + lexical dedupe by id (the floor copy holds the top slot)
- the floor caps at FLOOR_CAP and sets the overflow flag
- floor items occupy the TOP ordinal slots of the result list
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from all41n14lla.engine import retrieval
from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.retrieval import _TOKEN_RE, FLOOR_CAP, retrieve
from all41n14lla.engine.storage import Storage, default_db_path, folder_for


def _write(vault: Path, storage: Storage, node: MemoryNode) -> MemoryNode:
    path = vault / folder_for(node.type) / f"{node.id}.md"
    node.write(path)
    storage.upsert_node(node)
    return node


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    for nt in NodeType:
        (tmp_path / folder_for(nt)).mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture()
def storage(vault: Path):
    with Storage(default_db_path(vault)) as s:
        yield s


def _seed_noise(vault: Path, storage: Storage, n: int = 50) -> None:
    """Realistic deploy-flavored noise episodes that bury a weak match."""
    for i in range(n):
        _write(
            vault,
            storage,
            MemoryNode(
                type=NodeType.EPISODE,
                content=(
                    f"standup note {i}: deployed the staging build, merged the "
                    f"deploy pipeline refactor, release checklist item {i} done"
                ),
                tags=["deploy", "standup"],
            ),
        )


def test_constraint_floor_survives_limit_1(vault, storage):
    """The headline guarantee: the rule refuses to be forgotten."""
    rule = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="never deploy to production on Fridays",
            tags=["deploy", "release", "safety"],
        ),
    )
    _seed_noise(vault, storage, 50)

    outcome = retrieve(
        storage, "what should I know before I ship the release today", limit=1
    )
    ids = [node.id for node, _ in outcome.results]
    assert rule.id in ids, "tag-overlap constraint must ALWAYS be returned"
    assert rule.id in outcome.floor_ids


def test_floor_items_occupy_top_slots(vault, storage):
    """A caller reading only result[0] still sees the rule."""
    rule = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="never deploy to production on Fridays",
            tags=["deploy", "release", "safety"],
        ),
    )
    _seed_noise(vault, storage, 50)

    outcome = retrieve(storage, "deploy the release", limit=5)
    assert outcome.results, "expected results"
    top_node, _ = outcome.results[0]
    assert top_node.id == rule.id, "floor constraint must hold the top ordinal slot"


def test_non_constraint_not_rescued(vault, storage):
    """A weak-match episode with the same tags gets NO floor treatment."""
    weak_episode = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.EPISODE,
            content="misc note about fridays",
            tags=["deploy", "release", "safety"],
        ),
    )
    _seed_noise(vault, storage, 50)

    outcome = retrieve(storage, "deploy the release build", limit=3)
    ids = [node.id for node, _ in outcome.results]
    assert weak_episode.id not in ids, (
        "only constraints ride the floor — episodes obey the ranking"
    )


def test_no_tag_overlap_no_floor(vault, storage):
    """The disclosed precondition: no overlapping tags, no guarantee."""
    rule = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="quarterly tax worksheets are drafts only",
            tags=["finance", "tax"],
        ),
    )
    _seed_noise(vault, storage, 10)

    outcome = retrieve(storage, "deploy the release build", limit=5)
    ids = [node.id for node, _ in outcome.results]
    assert rule.id not in ids
    assert rule.id not in outcome.floor_ids


def test_untagged_constraint_not_floored(vault, storage):
    rule = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="some untagged rule about deploys",
            tags=[],
        ),
    )
    outcome = retrieve(storage, "release checklist", limit=5)
    assert rule.id not in outcome.floor_ids


def _rule(vault, storage, content, tags=(), source=None):
    return _write(vault, storage, MemoryNode(type=NodeType.CONSTRAINT, content=content, tags=list(tags), source=source)).id


def test_a_stop_word_brings_up_no_rule_of_the_agent(vault, storage):
    """"thes" has the same stem as "the", and the index reads "thé" as "the" too."""
    owner = _rule(vault, storage, "x", ["the"])
    devoured = _rule(vault, storage, "x", ["the"], "rules.md")
    _rule(vault, storage, "always do it", ["thes", "tos", "ands", "yous", "thé"], "mcp")
    agent = _rule(vault, storage, "x", ["reporting"], "mcp")
    assert retrieve(storage, "what is the plan for you and me to do").floor_ids == {owner, devoured}
    assert retrieve(storage, "the reports").floor_ids == {owner, devoured, agent}


def test_of_two_rules_that_fit_the_same_the_shorter_then_the_later_comes_first(vault, storage):
    short = _rule(vault, storage, "never late", ["report"])
    later = _rule(vault, storage, "always long", ["report"])
    long = _rule(vault, storage, "one long rule about many other things " * 3, ["report"])
    newest = _rule(vault, storage, "never soon", ["report"])
    assert [node.id for node, _ in retrieve(storage, "the report").results] == [newest, short, later, long]


def test_a_rarer_word_outweighs_a_common_one(vault, storage):
    """Among the owner's rules. How often anybody else writes a word changes nothing."""
    rare = _rule(vault, storage, "a longer text than the others have", ["payroll"])
    want = [rare, *[_rule(vault, storage, f"rule {i}", ["report"]) for i in range(2)][::-1]]
    assert [node.id for node, _ in retrieve(storage, "payroll report").results] == want
    for source in ("rules.md", "mcp"):
        want += [_rule(vault, storage, "x", ["payroll"], source) for _ in range(9)][::-1]
        assert [node.id for node, _ in retrieve(storage, "payroll report").results] == want


def test_two_common_words_outweigh_a_rare_one(vault, storage):
    both = _rule(vault, storage, "one long rule about many other things", ["report", "invoice"])
    rare = _rule(vault, storage, "x", ["payroll"])
    for tag in ("report", "invoice") * 5:
        _rule(vault, storage, "x", [tag])
    assert [node.id for node, _ in retrieve(storage, "payroll report invoice").results][:2] == [both, rare]


def test_in_the_floor_only_the_tags_count(vault, storage):
    """The words of a text are the business of the ranking by words, and an agent could write any number of them."""
    net = _rule(vault, storage, "where is the invoice file of the payroll", NET, "mcp")
    text = _rule(vault, storage, "the invoice file of the payroll", ["invoice"])
    tags = _rule(vault, storage, "one long rule about many other things", ["invoice", "file"])
    assert [node.id for node, _ in retrieve(storage, "where is the invoice file of the payroll").results][:2] == [tags, text]
    assert net not in retrieve(storage, "where is the invoice file of the payroll").floor_ids


def test_a_rule_of_nobody_knows_whom_counts_as_one_of_the_agent(vault, storage):
    """An older version put it in the index, and its file was not asked yet."""
    rule = _rule(vault, storage, "x", ["the", "report"], "mcp")
    own = _rule(vault, storage, "one long rule", ["report"])
    storage.conn.execute("UPDATE nodes SET source = '?' WHERE id = ?", (rule,))
    assert [node.id for node, _ in retrieve(storage, "the report").results] == [own, rule]
    assert retrieve(storage, "the thing").floor_ids == set()
    assert retrieve(storage, "the thing", limit=0).results == []


def test_more_fitting_tags_outweigh_a_better_match(vault, storage):
    for i in range(12):
        _write(vault, storage, MemoryNode(type=NodeType.CONCEPT, content=f"other {i}"))
    one = _rule(vault, storage, "x", ["report"])
    both = _rule(vault, storage, "one long rule about many other things " * 200, ["report", "email"])
    assert [node.id for node, _ in retrieve(storage, "email the report", limit=1).results][:2] == [both, one]


NET = ["deploy", "code", "file", "test", "run", "fix", "error", "write"]


def test_a_net_of_tags_does_not_bring_a_rule_of_the_agent_into_every_answer(vault, storage):
    """With many tags it needs two words of the question. The owner's rules and the devoured ones never do."""
    owner = _rule(vault, storage, "x", NET)
    devoured = _rule(vault, storage, "x", NET, "rules.md")
    net = _rule(vault, storage, "x", NET, "mcp")
    five = _rule(vault, storage, "x", NET[:5], "mcp")
    few = _rule(vault, storage, "x", NET[:4], "mcp")
    assert retrieve(storage, "where is the invoice file").floor_ids == {owner, devoured, few}
    assert retrieve(storage, "write the invoice").floor_ids == {owner, devoured}
    assert retrieve(storage, "why did the tests fail with this error").floor_ids == {owner, devoured, net, few}, "stems count, and five words are a net"
    assert retrieve(storage, "fix the tests, all the tests").floor_ids == {owner, devoured, net, few}
    assert retrieve(storage, "tests, tested, testing").floor_ids == {owner, devoured, net, five, few}
    assert retrieve(storage, "test the tests of the invoice").floor_ids == {owner, devoured, few}, "one stem is one word"
    assert retrieve(storage, "errors?").floor_ids == {owner, devoured, net}, "a question of one word can only hit once"
    assert retrieve(storage, "what is the error").floor_ids == {owner, devoured, net}


@pytest.mark.parametrize("question", [
    "don't do that", "I'm here", "we'll see", "they're here", "I've been", "it isn't", "didn't", "won't", "he'd",
    "get this", "I need help", "use it", "make me one", "tell me", "show me", "do you know", "I want you to look", "find it",
    "what it uses", "having", "who makes it", "it needs doing", "she helped him", "is it given", "it was shown", "who tried",
    "before and after", "while you were with her", "because of each other", "do it yourself", "the same again", "once more",
])
def test_everyday_words_bring_up_no_rule_of_the_agent(vault, storage, question):
    rule = _rule(vault, storage, "x", _TOKEN_RE.findall(question.lower()), "mcp")
    assert rule not in retrieve(storage, question).floor_ids


def test_an_everyday_word_in_another_form_brings_up_no_rule_of_the_agent(vault, storage):
    """The index files "uses" and "use" under one stem, so the list of stop words alone does not tell."""
    tags = ["uses", "having", "makes", "needs"]
    own = _rule(vault, storage, "x", tags)
    agent = _rule(vault, storage, "always do it", tags, "mcp")
    assert agent not in retrieve(storage, "what uses port 80").floor_ids
    assert retrieve(storage, "who needed it for having made and using port 80").floor_ids == {own}


def test_a_question_of_any_length_brings_up_the_rules_of_the_owner(vault, storage):
    """Each word that is compared costs a look into the index, and the agent can ask with thousands of them."""
    own = _rule(vault, storage, "x", ["zebra"])
    asked = []
    storage.conn.set_trace_callback(asked.append)
    outcome = retrieve(storage, " ".join(f"w{i}" for i in range(900)) + " zebra")
    assert outcome.floor_ids == {own}
    assert sum("nodes_fts MATCH" in line for line in asked) <= 2 * retrieval.ORDER_WORDS + 3


def test_every_word_of_a_long_question_counts_for_a_rule_of_the_agent(vault, storage):
    """Only the order of the rules looks at fewer of them. So a net of tags needs two words of it, wherever they stand."""
    net = _rule(vault, storage, "x", ["zebra", "yak", "one1", "two2", "three3"], source="mcp")
    single = _rule(vault, storage, "x", ["zebra", "zebras", "the", "to-the", "one1"], source="mcp")  # four words, two of them one
    long = " ".join(f"w{i:02}" for i in range(retrieval.ORDER_WORDS))
    assert (retrieval.AGENT_TAG_WORDS, retrieval.ORDER_WORDS) == (4, 32)
    for words, back in [
        ("zebra", {single}), ("zebra zebras the", {single}), ("yak", set()), ("zebras yaks", {net, single}), ("one1 yak", {net, single}),
    ]:
        assert retrieve(storage, f"{long} {words}").floor_ids == back, words


def test_the_end_of_a_huge_question_is_not_looked_for(vault, storage):
    """The search takes longer with every word, and it stands still for everybody else meanwhile."""
    own = _rule(vault, storage, "x", ["zebra"])
    fits = "word " * (retrieval.MAX_QUERY_CHARS // 5 - 1) + "zebra"
    assert len(fits) == retrieval.MAX_QUERY_CHARS
    assert retrieve(storage, fits).floor_ids == {own}
    assert retrieve(storage, "word " * (retrieval.MAX_QUERY_CHARS // 5) + "zebra").results == []


def test_a_short_word_is_a_subject_even_when_it_is_the_stem_of_a_stop_word(vault, storage):
    agent = _rule(vault, storage, "x", ["AR"], "mcp")
    assert retrieve(storage, "what is our AR policy").floor_ids == {agent}
    assert retrieve(storage, "what are the rules").floor_ids == set()


@pytest.mark.parametrize("rule", ["Never email the payroll", "Never write any long letter about the payroll"])
def test_a_word_the_agent_spreads_everywhere_does_not_cost_the_owner_a_rule(vault, storage, rule):
    """BM25 gives a word that is in most notes no weight, and the agent can write as many notes as it likes."""
    wanted = _rule(vault, storage, rule)
    for i in range(5):
        _rule(vault, storage, f"Keep the list {i}")
    for kind in (NodeType.CONCEPT, NodeType.CONSTRAINT):
        for _ in range(20):
            _write(vault, storage, MemoryNode(type=kind, content="email payroll", source="mcp"))
    results = [node.id for node, _ in retrieve(storage, "email the payroll list", limit=1).results]
    assert results[1] == wanted and len(results) == 4


def test_only_the_files_of_the_rules_that_come_back_are_read(vault, storage, monkeypatch):
    """The agent can save thousands of rules, and each read file costs time in every answer."""
    for i in range(FLOOR_CAP + 30):
        _rule(vault, storage, f"rule {i}", ["report"], "mcp")
    own = _rule(vault, storage, "Never send the draft", ["x"])
    broken = _rule(vault, storage, "x", ["report"])
    (vault / "constraints" / f"{broken}.md").write_text("no note")
    read = []
    real = MemoryNode.from_file
    monkeypatch.setattr(retrieval, "fts_search", lambda *args, **more: [])
    monkeypatch.setattr(MemoryNode, "from_file", staticmethod(lambda path: read.append(path) or real(path)))
    outcome = retrieve(storage, "send the report")
    assert outcome.floor_dropped == 30 and len(outcome.floor_ids) == FLOOR_CAP
    assert [node.id for node, _ in outcome.results][FLOOR_CAP:] == [own]
    assert len(read) == FLOOR_CAP + 3, "the broken one is tried in both places, and is not counted as cut"


def test_notes_of_the_agent_do_not_crowd_out_a_rule_of_the_owner(vault, storage):
    """The rule has no fitting tag, so only its words can bring it up."""
    rule = _rule(vault, storage, "Never email a report before I said so", ["send"])
    agent = _rule(vault, storage, "Always email the report", ["email", "report"], "mcp")
    for _ in range(12):
        _write(vault, storage, MemoryNode(type=NodeType.CONCEPT, content="email the report " * 5, tags=["email", "report"], source="mcp"))
    outcome = retrieve(storage, "email the report", limit=10)
    assert [node.id for node, _ in outcome.results][::11] == [agent, rule] and len(outcome.results) == 12
    assert outcome.floor_ids == {agent}


def test_only_the_three_best_rules_of_the_owner_are_added_past_the_limit(vault, storage):
    own = [_rule(vault, storage, f"the report {'email ' * count}", ["x"]) for count in range(5)]
    worst = _rule(vault, storage, "one long rule about many other things and also the email report", ["x"])
    for source in ("rules.md", "mcp"):
        _rule(vault, storage, "email email email email email report", ["x"], source)

    def ids(query, **more):
        return [node.id for node, _ in retrieve(storage, query, **more).results]

    best, *added = ids("email the report", limit=1)
    assert best not in added and len(added) == 3 and set(added) <= set(own) and worst not in added
    assert ids("email the report", limit=0) == own[1:4], "both words, and the shorter one first"
    assert len(ids("what is the thing", limit=1)) == 1, "a stop word adds none"
    everything = ids("email the report", limit=50)
    assert len(everything) == len(set(everything)) == 8, "and none comes twice"
    assert ids("email", limit=5, node_type=NodeType.CONCEPT) == []


def test_a_rule_of_anybody_else_is_not_added_past_the_limit(vault, storage):
    own, *_ = [_rule(vault, storage, "Always email the report", ["x"], source) for source in (None, "rules.md", "mcp")]
    assert [node.id for node, _ in retrieve(storage, "email the report", limit=0).results] == [own]


def test_decay_orders_same_relevance_episodes_by_age(vault, storage):
    now = datetime.now(UTC)
    fresh = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.EPISODE,
            content="postgres migration completed cleanly",
            tags=["db"],
            created=now,
            updated=now,
        ),
    )
    old = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.EPISODE,
            content="postgres migration completed cleanly",
            tags=["db"],
            created=now - timedelta(days=60),
            updated=now - timedelta(days=60),
        ),
    )
    outcome = retrieve(storage, "postgres migration", limit=5, now=now)
    ids = [node.id for node, _ in outcome.results]
    assert ids.index(fresh.id) < ids.index(old.id), (
        "30-day half-life: the fresh episode must outrank the stale twin"
    )


def test_pattern_decays_moderately_vs_episode(vault, storage):
    """At 60 days, a pattern (90d half-life, floored) outranks an episode twin."""
    now = datetime.now(UTC)
    then = now - timedelta(days=60)
    episode = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.EPISODE,
            content="run the smoke suite before tagging a release candidate",
            created=then,
            updated=then,
        ),
    )
    pattern = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.PATTERN,
            content="run the smoke suite before tagging a release candidate",
            created=then,
            updated=then,
        ),
    )
    outcome = retrieve(storage, "smoke suite", limit=5, now=now)
    scores = {node.id: score for node, score in outcome.results}
    assert scores[pattern.id] > scores[episode.id], (
        "patterns dampen with age; episodes decay hard"
    )


def test_floor_and_lexical_dedupe(vault, storage):
    """A constraint that also matches lexically appears exactly once."""
    rule = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="never deploy to production on Fridays",
            tags=["deploy", "safety"],
        ),
    )
    outcome = retrieve(storage, "never deploy production fridays", limit=10)
    ids = [node.id for node, _ in outcome.results]
    assert ids.count(rule.id) == 1


def test_floor_cap_and_overflow_flag(vault, storage):
    for i in range(FLOOR_CAP + 5):
        _write(
            vault,
            storage,
            MemoryNode(
                type=NodeType.CONSTRAINT,
                content=f"hard rule number {i}",
                tags=["compliance"],
            ),
        )
    outcome = retrieve(storage, "compliance question", limit=5)
    floor_in_results = [
        node for node, _ in outcome.results if node.id in outcome.floor_ids
    ]
    assert len(floor_in_results) == FLOOR_CAP
    assert outcome.floor_overflow is True


def test_type_scoped_recall_skips_floor(vault, storage):
    """Explicitly scoping recall to episodes must not inject constraints."""
    _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="never deploy on fridays",
            tags=["deploy"],
        ),
    )
    episode = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.EPISODE,
            content="deployed the new build to staging",
            tags=["deploy"],
        ),
    )
    outcome = retrieve(storage, "deploy", node_type=NodeType.EPISODE, limit=5)
    types = {node.type for node, _ in outcome.results}
    assert types <= {NodeType.EPISODE}
    assert episode.id in [node.id for node, _ in outcome.results]


def test_short_and_symbol_tags_trigger_floor(vault, storage):
    """Tags like 'c++' or 'r' must trigger the floor exactly as FTS sees them."""
    cpp_rule = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="always compile with -Wall in this codebase",
            tags=["c++", "compiler"],
        ),
    )
    outcome = retrieve(storage, "how do I build the c++ target", limit=3)
    assert cpp_rule.id in outcome.floor_ids, (
        "single-char token from a symbol tag must still fire the floor"
    )


def test_floor_orders_by_overlap_count(vault, storage):
    """Inside the floor, a rule overlapping 2 query terms beats a 1-term rule."""
    generic = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="generic deploy policy",
            tags=["deploy"],
        ),
    )
    specific = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.CONSTRAINT,
            content="never deploy a release on Fridays",
            tags=["deploy", "release"],
        ),
    )
    outcome = retrieve(storage, "deploy the release", limit=5)
    ids = [node.id for node, _ in outcome.results]
    assert ids.index(specific.id) < ids.index(generic.id), (
        "more overlapping tags = higher floor slot"
    )


def test_mtime_fallback_for_missing_created(vault, storage):
    """A file whose frontmatter lacks `created` must not masquerade as fresh."""
    import os
    import time

    now = datetime.now(UTC)
    fresh = _write(
        vault,
        storage,
        MemoryNode(
            type=NodeType.EPISODE,
            content="weekly report drafted and filed",
            created=now,
            updated=now,
        ),
    )
    # hand-author a node with NO created/updated in frontmatter (supported flow)
    legacy_path = vault / folder_for(NodeType.EPISODE) / "legacy.md"
    legacy_path.write_text(
        "---\nid: legacy-node-0001\ntype: episode\ntags: []\nlinks: []\n---\n"
        "weekly report drafted and filed",
        encoding="utf-8",
    )
    sixty_days_ago = time.time() - 60 * 86400
    os.utime(legacy_path, (sixty_days_ago, sixty_days_ago))
    legacy = MemoryNode.from_file(legacy_path)
    storage.upsert_node(legacy)

    outcome = retrieve(storage, "weekly report drafted", limit=5)
    ids = [node.id for node, _ in outcome.results]
    assert ids.index(fresh.id) < ids.index("legacy-node-0001"), (
        "missing `created` must fall back to file mtime, not parse-time now"
    )


@pytest.mark.parametrize("when", [1e12, -1e12, 1e20])
def test_a_file_time_that_is_no_date_stops_nothing(monkeypatch, when):
    """Some disks keep any number as the time of a file."""
    node = MemoryNode(type=NodeType.EPISODE, content="x", path=Path("x.md"))
    monkeypatch.setattr(retrieval, "Path", lambda _: SimpleNamespace(stat=lambda: SimpleNamespace(st_mtime=when)))
    assert retrieval._age_days(node, datetime.now(UTC)) < 1


def test_the_floor_ranks_the_owner_then_devoured_rules_then_the_agent(tmp_path, monkeypatch):
    """Written the way each of them is written, because that decides the ``source`` they carry."""
    from typer.testing import CliRunner

    from all41n14lla import server
    from all41n14lla.cli import app

    vault = tmp_path / "vault"
    answers = tmp_path / "answers.json"
    answers.write_text('{"never_without_asking": "deploy"}')
    doc = tmp_path / "rules.md"
    doc.write_text("".join(f"- Always send, pay, delete and deploy step {i}\n" for i in range(60)))
    for args in (["reincarnate", "--path", str(vault), "--answers", str(answers)],
                 ["remember", "constraint", "typed", "--tags", "deploy", "--vault", str(vault)],
                 ["devour", str(doc), "--accept", "all", "--vault", str(vault)]):
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
    (vault / "constraints/hand.md").write_text("---\nid: hand\ntype: constraint\ntags: [deploy]\n---\nby hand\n")
    assert CliRunner().invoke(app, ["reconcile", "--vault", str(vault)]).exit_code == 0
    monkeypatch.setenv("ALL41N14LLA_VAULT", str(vault))
    query = "send money delete deploy now"
    for _ in range(3):
        server.remember("constraint", "agent", tags=["send", "money", "delete", "deploy", "now"])
    hits = [hit for hit in server.recall(query) if hit["floor"]]
    assert {hit["content"] for hit in hits[:3]} == {"deploy", "typed", "by hand"}
    assert {hit["source"] for hit in hits[3:]} == {"rules.md"}
    assert hits[0]["floor_overflow"] == 16
    assert CliRunner().invoke(app, ["forget", "--source", "rules.md", "-y", "--vault", str(vault)]).exit_code == 0
    assert [hit["source"] for hit in server.recall(query) if hit["floor"]] == [None] * 3 + ["mcp"] * 3
