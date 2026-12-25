"""Per-type retrieval policies — the deterministic constraint floor + typed rescoring.

This module implements the retrieval contract the README promises:

- **Constraints** whose tags overlap the query are ALWAYS returned. They are
  fetched on a separate, uncapped code path (the "constraint floor") keyed on
  tag overlap — a deterministic guarantee, not a ranking. A weak lexical match
  cannot drop a hard rule, by construction. Floor items are returned in the
  top ordinal slots so even a caller that only reads the first few results
  sees the rule. Constraints never decay.
- **Concepts** rank by lexical score plus a tag-overlap bonus.
- **Patterns** add a moderate recency boost (90-day half-life, floored so old
  playbooks are dampened, never erased).
- **Episodes** add a strong temporal decay (30-day half-life) — recent events
  outrank stale ones at equal relevance.

The precondition, stated out loud: the floor fires only when query terms
overlap a constraint's tags (stem-aware via the index's Porter tokenizer).
An untagged constraint, or a query with no overlapping terms, does not
trigger it. ``doctor`` reports untagged constraints for exactly this reason.
The notes of an agent still cannot crowd out such a rule: of the owner's rules
that match by their words and missed the limit, the best ``RULES_BY_WORDS``
are added at the end.

The floor carries a safety cap (``FLOOR_CAP``) so one hot tag cannot blow out
the caller's context window; when the cap trims matches the result's
``floor_overflow`` flag is set so the caller knows the floor was truncated.

Everything here is pure stdlib math over the existing SQLite index —
offline, deterministic, $0 per call.
"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from itertools import islice
from pathlib import Path

from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.search import search as fts_search
from all41n14lla.engine.storage import NOT_KNOWN, Storage, inside_vault

logger = logging.getLogger(__name__)

# ── tuning knobs ─────────────────────────────────────────────────────────────
FLOOR_CAP = 50                # max constraints the floor injects (context-window guard)
RULES_BY_WORDS = 3            # the owner's rules past the limit that are added at the end
AGENT_TAG_WORDS = 4           # with more of them, a rule of the agent needs two words of the question
MAX_QUERY_CHARS = 5_000       # the rest of a longer question is not looked for
ORDER_WORDS = 32              # of a longer question, as many words are counted for the order of the rules
LEXICAL_POOL = 200            # candidate pool fetched before rescoring
TAG_BONUS_PER_OVERLAP = 0.25  # multiplicative bonus per overlapping tag (capped at 2)
EPISODE_HALF_LIFE_DAYS = 30.0  # strong decay — the 30-day half-life recipe
PATTERN_HALF_LIFE_DAYS = 90.0  # moderate recency for playbooks
PATTERN_RECENCY_FLOOR = 0.6   # patterns are dampened by age, never erased

# Mirrors FTS5's unicode61-family tokenization: split on non-alphanumeric,
# keep single-char tokens ("c++" → "c", "r" → "r") so short/symbol tags can
# still trigger the floor exactly as the index sees them. Letters and digits of
# any script count, as they do in the index.
_TOKEN_RE = re.compile(r"[^\W_]+")

# They say nothing about the subject, so a rule must not come up because of one. In a question every form of them
# counts ("uses", "needed"), see ``_subject``; the forms that the stemmer does not connect stand here themselves.
STOP_WORDS = frozenset("""
    a an am as at be by do he if in is it me my no of on or so to up us we i s t
    the and for are but nor not you your yours our ours their theirs they them its this that these those
    she her hers him his myself yourself yourselves ourselves himself herself itself themselves whom
    because until while during before after between through against above below over under off down again once
    both each few most other such own same too
    what who how why when where which with from into out about all any can could should
    would will may might must have has had was were been being does did here there then
    than also just only some more every very please now always never
    don doesn didn isn aren wasn weren hasn haven hadn won wouldn couldn shouldn ain ll re ve m d
    get got gotten give gave given let make made need want use used using like know knew known think say said tell told
    show shown see seen look find found help try tried keep kept take took taken put done one
""".split())  # noqa: SIM905 — a word list reads better than a hundred quoted strings


@dataclass
class RetrievalResult:
    """Ranked retrieval output: floor items first, then rescored lexical hits."""

    results: list[tuple[MemoryNode, float]] = field(default_factory=list)
    floor_ids: set[str] = field(default_factory=set)
    floor_dropped: int = 0

    @property
    def floor_overflow(self) -> bool:
        return self.floor_dropped > 0


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def _age_days(node: MemoryNode, now: datetime) -> float:
    """Age in days from ``created``, preferring file mtime when ``created`` is
    absent from the frontmatter.

    ``nodes._parse_dt`` silently defaults a missing ``created`` to *now*, which
    would make an old hand-written file masquerade as fresh. Detect that case
    (parse-time "now" on a file whose mtime is meaningfully older) and fall
    back to the mtime.
    """
    created = node.created
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if node.path is not None:
        try:
            mtime = datetime.fromtimestamp(
                Path(node.path).stat().st_mtime, tz=UTC
            )
            fresh_created = created > now - timedelta(seconds=120)
            much_older_file = mtime < created - timedelta(seconds=120)
            if fresh_created and much_older_file:
                created = mtime
        except (OSError, OverflowError, ValueError):
            pass  # no file, a file time that is no date, or a `created` with no date before it
    return max(0.0, (now - created).total_seconds() / 86400.0)


def _decay(age_days: float, half_life_days: float) -> float:
    """Exponential decay: 1.0 at age 0, 0.5 at one half-life. Pure math, $0."""
    return math.exp(-math.log(2.0) * age_days / half_life_days)


def _tag_overlap(node: MemoryNode, query_tokens: set[str]) -> int:
    node_tokens: set[str] = set()
    for tag in node.tags:
        node_tokens |= _tokenize(str(tag))
    return len(node_tokens & query_tokens)


def _rescore(
    node: MemoryNode, score: float, query_tokens: set[str], now: datetime
) -> float:
    """Apply the per-type policy to a lexical BM25 score (higher = better)."""
    bonus = 1.0 + TAG_BONUS_PER_OVERLAP * min(_tag_overlap(node, query_tokens), 2)
    if node.type is NodeType.EPISODE:
        return score * bonus * _decay(_age_days(node, now), EPISODE_HALF_LIFE_DAYS)
    if node.type is NodeType.PATTERN:
        recency = _decay(_age_days(node, now), PATTERN_HALF_LIFE_DAYS)
        return score * bonus * (
            PATTERN_RECENCY_FLOOR + (1.0 - PATTERN_RECENCY_FLOOR) * recency
        )
    # concepts (and any lexically-matched constraints) — no time penalty
    return score * bonus


def _stems(texts: Iterable[str]) -> dict[str, set[str]]:
    """How the index files the words of each of *texts*. SQLite's own tokenizer says it, so the two never differ."""
    listed = sorted(set(texts))
    found: dict[str, set[str]] = {text: set() for text in listed}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE texts USING fts5(text, tokenize='porter')")
        db.execute("CREATE VIRTUAL TABLE stems USING fts5vocab(texts, 'instance')")
        db.executemany("INSERT INTO texts (rowid, text) VALUES (?, ?)", enumerate(listed))
        for stem, place in db.execute("SELECT term, doc FROM stems"):
            found[listed[place]].add(stem)
    return found


@cache
def _stop_stems() -> frozenset[str]:
    return frozenset().union(*_stems(STOP_WORDS).values())


def _subject(query_tokens: set[str]) -> dict[str, str]:
    """What a question is about: its words without the stop words, in any form of theirs, one word for each stem.

    A word of one or two letters is only a stop word when it is in the list: "AR" is a subject and also the stem of "are".
    """
    return {
        stem: word for word, stems in _stems(query_tokens - STOP_WORDS).items() for stem in stems
        if len(word) < 3 or stem not in _stop_stems()
    }


def _matching_rules(storage: Storage, tokens: Iterable[str], column: str = "") -> list[sqlite3.Row]:
    """The row, tags, length and score of every constraint with one of *tokens* in it, or in one *column*."""
    terms = " OR ".join(f'"{t}"' for t in sorted(tokens))
    if not terms:
        return []
    return storage.conn.execute(
        """
        SELECT n.id, n.path, n.source, n.updated, nodes_fts.tags, length(nodes_fts.content) AS length,
               bm25(nodes_fts) AS score
        FROM nodes_fts
        JOIN nodes n ON n.id = nodes_fts.id
        WHERE nodes_fts MATCH ? AND n.type = ?
        """,
        (f"{column}({terms})", NodeType.CONSTRAINT.value),
    ).fetchall()


def _whose(row: sqlite3.Row) -> int:
    """2 for a rule of the owner, who writes no source, 1 for a devoured one, 0 for one of the agent or of nobody knows whom."""
    return 2 if row["source"] is None else int(row["source"] not in ("mcp", NOT_KNOWN))


class _Order:
    """Which rules fit the *words* of a question best. Notes of others than the owner have no say in it, as they would through BM25."""

    def __init__(self, storage: Storage, words: list[str], column: str = "") -> None:
        self.hits: dict[str, int] = defaultdict(int)  # how many of the words a rule has in it, by their stems
        self.rare: dict[str, float] = defaultdict(float)  # and how few of the owner's rules have them too
        for word in words[:ORDER_WORDS]:
            rows = _matching_rules(storage, [word], column)
            owned = sum(row["source"] is None for row in rows)
            for row in rows:
                self.hits[row["id"]] += 1
                self.rare[row["id"]] += 1 / (1 + owned)

    def best_first(self, rows: Iterable[sqlite3.Row]) -> list[sqlite3.Row]:
        """The owner's first. Then more of the words, rarer ones, a shorter text and a later change."""
        def rank(row: sqlite3.Row) -> tuple[int, int, float, int, str]:
            return _whose(row), self.hits[row["id"]], self.rare[row["id"]], -row["length"], row["updated"]

        return sorted(rows, key=rank, reverse=True)


def _read(storage: Storage, rows: Iterable[sqlite3.Row]) -> Iterator[tuple[MemoryNode, float]]:
    for row in rows:
        path = Path(row["path"])
        if not inside_vault(storage.db_path.parent.parent, path) or not path.exists():
            continue
        try:
            yield MemoryNode.from_file(path), -float(row["score"])
        except (OSError, ValueError) as exc:  # one broken rule must not hide the others
            logger.debug("the floor skips %s: %s", path, exc)


def _constraint_floor(
    storage: Storage, query_tokens: set[str]
) -> tuple[list[tuple[MemoryNode, float]], int]:
    """Fetch ALL constraints whose tags overlap the query tokens.

    Separate, uncapped (up to ``FLOOR_CAP``) code path: a column-scoped FTS
    MATCH on the ``tags`` column, restricted to ``type = 'constraint'``, with
    no lexical-rank cutoff. Returns ``(items, overflow)``. The index ranks them,
    so only the files of the rules that are returned are read.
    """
    # The agent picks its tags freely, and "tos" has the same stem as "to". So a rule of the agent needs a
    # word that says something, and two of them when its tags are a net that catches every question.
    subject = _subject(query_tokens)
    order = _Order(storage, list(subject.values()), "tags : ")
    matching = _matching_rules(storage, query_tokens, "tags : ")
    tags = _stems(row["tags"] for row in matching if not _whose(row))

    def fits(row: sqlite3.Row) -> bool:
        if _whose(row):
            return True
        its_own = tags[row["tags"]]
        net = len(subject) > 1 and len(its_own) > AGENT_TAG_WORDS
        return len(its_own & subject.keys()) >= (2 if net else 1)

    # Neither a devoured rule nor one of the agent may push the owner's past the cap.
    # Within the floor, more overlapping tags = more relevant rule. Keeps the
    # permissive any-overlap contract while stopping generic single-tag rules
    # from dominating the top slots.
    rows = iter(order.best_first(filter(fits, matching)))
    items = list(islice(_read(storage, rows), FLOOR_CAP))
    return items, len(list(rows))


def retrieve(
    storage: Storage,
    query: str,
    node_type: NodeType | None = None,
    limit: int = 10,
    now: datetime | None = None,
) -> RetrievalResult:
    """Type-aware retrieval: constraint floor first, then rescored lexical hits.

    ``limit`` caps the *lexical* results; floor constraints are exempt from the
    cutoff and occupy the top ordinal slots (so a caller reading only the first
    result still sees the rule). Up to ``RULES_BY_WORDS`` rules of the owner that
    match and missed the limit follow at the end. When ``node_type`` restricts the search to a
    non-constraint type, the caller has explicitly scoped the recall and the
    floor is not injected.
    """
    now = now or datetime.now(UTC)
    query = query[:MAX_QUERY_CHARS]
    query_tokens = _tokenize(query)

    floor: list[tuple[MemoryNode, float]] = []
    overflow = 0
    if node_type in (None, NodeType.CONSTRAINT):
        floor, overflow = _constraint_floor(storage, query_tokens)

    lexical = fts_search(storage, query, node_type=node_type, limit=LEXICAL_POOL)
    rescored = sorted(
        (
            (node, _rescore(node, score, query_tokens, now))
            for node, score in lexical
        ),
        key=lambda pair: pair[1],
        reverse=True,
    )

    floor_ids = {node.id for node, _ in floor}
    merged = list(floor)
    for node, score in rescored:
        if len(merged) >= len(floor) + limit:
            break
        if node.id in floor_ids:
            continue  # dedupe — the floor copy already holds the top slot
        merged.append((node, score))
    if node_type in (None, NodeType.CONSTRAINT):
        there = {node.id for node, _ in merged}
        words = list(_subject(query_tokens).values())
        own = [row for row in _matching_rules(storage, words) if row["source"] is None and row["id"] not in there]
        merged += islice(_read(storage, _Order(storage, words).best_first(own)), RULES_BY_WORDS)

    return RetrievalResult(results=merged, floor_ids=floor_ids, floor_dropped=overflow)
