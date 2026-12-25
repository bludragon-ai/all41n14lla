"""Model-agnostic repetition detection for streaming text output."""

from __future__ import annotations

import logging
import re
from collections import Counter, deque
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from io import StringIO
from itertools import chain

logger = logging.getLogger(__name__)

_COMPLETE_SEGMENT = re.compile(r"\n|(?<!\d)[.!?](?:\s+|$)")
_LIST_PREFIX = re.compile(r"^\s*(?:[-*•]|\d+[.)]|[A-Za-z][.)])\s+")
_WORD = re.compile(r"[\w']+")

# Every new segment is compared with about 200 earlier ones. One stream may compare this much by
# letters (counted in characters, so the same text always gives the same answer): about 20 KB of
# prose. Past it, letters are compared with the last few segments only, because a loop repeats its
# most recent lines. Older ones are compared by words.
LETTER_BUDGET = 30_000_000
RECENT_SEGMENTS = 8
# Past the first budget a cheap test comes first, and few pairs that are no repeat pass it. This
# is what text made to pass it may still spend. After that, only whole words are compared.
RECENT_BUDGET = 10_000_000
# The lengths do not show what a slow comparison costs: text of two letters costs many times more
# than prose. So the letter pairs it looks at are counted too. Prose stays far below these limits.
# They stop text made to be slow: first the comparison with all segments, then every slow one, and
# last the one that is running, because one pair of long segments can cost more than all the others.
FULL_WORK = 8_000_000
ALL_WORK = 12_000_000
LAST_WORK = 24_000_000
MAX_SLOTS = 65_536
HISTORY = 200
MAX_WINDOW_CHARS = 2_000


class _TooSlow(Exception):
    pass


class _Letters(SequenceMatcher):
    """Counts the letter pairs it looks at, and stops at ``LAST_WORK``."""

    work = 0

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        self.work += sum(len(self.b2j.get(letter, ())) for letter in self.a[alo:ahi])
        if self.work > LAST_WORK:
            raise _TooSlow
        return super().find_longest_match(alo, ahi, blo, bhi)


@dataclass(frozen=True)
class RepetitionMatch:
    """Observable details about the segment that caused a stream cutoff."""

    position: int
    similarity: float
    repeated_segment: str
    prior_segment: str


class RepetitionGuard:
    """Yield a text stream until a new segment substantially repeats prior output."""

    def __init__(
        self,
        threshold: float = 0.82,
        window_chars: int = 150,
        minimum_segment_chars: int = 12,
    ) -> None:
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("threshold must be between 0 and 1")
        if not 1 <= window_chars <= MAX_WINDOW_CHARS:
            raise ValueError(f"window_chars must be between 1 and {MAX_WINDOW_CHARS}")
        if minimum_segment_chars < 1:
            raise ValueError("minimum_segment_chars must be positive")

        self.threshold = threshold
        self.window_chars = window_chars
        self.minimum_segment_chars = minimum_segment_chars
        self.loop_detected = False
        self.match: RepetitionMatch | None = None
        self._start()

    def _start(self) -> None:
        self._output = StringIO()
        # For each earlier segment: its text, the part that is compared, its words and its letters.
        self._history: list[tuple[str, str, set[str], int]] = []
        self._dropped = 0  # segments that are no longer in the history
        self._where: dict[str, deque[int]] = {}  # for each word, the numbers of the segments with it
        self._slots: dict[tuple[str, int], int] = {}
        self._letters = _Letters(None, "", "", autojunk=False)
        self._budget = LETTER_BUDGET
        self._recent_budget = RECENT_BUDGET
        self.weaker_check = False

    @property
    def output(self) -> str:
        return self._output.getvalue()

    def feed(self, chunks: Iterable[str]) -> Iterator[str]:
        """Yield safe text pieces and stop before the first repeated segment."""
        self.loop_detected = False
        self.match = None
        self._start()
        pending = StringIO()
        previous = ""

        for chunk in chunks:
            if not isinstance(chunk, str):
                raise TypeError("all chunks must be strings")
            if not chunk:
                continue
            # Keep one character for the digit lookbehind across chunks.
            text = previous + chunk
            start = len(previous)
            for match in _COMPLETE_SEGMENT.finditer(text, start):
                pending.write(text[start:match.end()])
                piece = pending.getvalue()
                pending = StringIO()
                start = match.end()
                if self._detect(piece):
                    return
                self._output.write(piece)
                yield piece
            pending.write(text[start:])
            previous = chunk[-1]

        if pending.tell():
            piece = pending.getvalue()
            if not self._detect(piece):
                self._output.write(piece)
                yield piece

    def _detect(self, segment: str) -> bool:
        normalized = _normalize(segment)
        if len(normalized) < self.minimum_segment_chars:
            return False

        normalized = normalized[-self.window_chars :]
        words = set(_WORD.findall(normalized))
        bag = self._bag(normalized)
        by_words = self._word_ratios(words)
        best_ratio = 0.0
        best_prior = ""
        places: dict[str, int] = {}
        recent = len(self._history) - RECENT_SEGMENTS
        order: Iterable[int] = range(len(self._history))
        if not self._full():
            order = sorted({*by_words, *range(max(recent, 0), len(self._history))})
        for index in order:
            prior_original, prior, _, prior_bag = self._history[index]
            full = self._full()
            if not full:
                self.weaker_check = True
            ratio = by_words.get(index, 0.0)
            if full or index >= recent:
                bound = 2 * (bag & prior_bag).bit_count() / (len(prior) + len(normalized))
                ratio = max(ratio, self._letter_ratio(normalized, places, prior, bound, best_ratio, full))
            if ratio > best_ratio:
                best_ratio = ratio
                best_prior = prior_original

        for word in words:
            self._where.setdefault(word, deque()).append(self._dropped + len(self._history))
        self._history.append((segment, normalized, words, bag))
        if len(self._history) > HISTORY:
            for word in self._history.pop(0)[2]:
                self._where[word].popleft()
                if not self._where[word]:
                    del self._where[word]
            self._dropped += 1
        if best_ratio < self.threshold:
            return False

        self.loop_detected = True
        self.match = RepetitionMatch(
            position=self._output.tell(),
            similarity=best_ratio,
            repeated_segment=segment.strip(),
            prior_segment=best_prior.strip(),
        )
        # Log only where and how strongly it matched. The repeated text is model or user
        # content: it stays in ``self.match`` / ``result()`` for the caller, never in logs.
        logger.warning(
            "Repetition guard stopped output at character %d "
            "(similarity %.3f, repeated %d chars, prior %d chars)",
            self.match.position,
            self.match.similarity,
            len(self.match.repeated_segment),
            len(self.match.prior_segment),
        )
        return True

    def _full(self) -> bool:
        """True while a new segment is still compared by letters with all earlier ones."""
        return self._budget > 0 and self._letters.work < FULL_WORK

    def _word_ratios(self, words: set[str]) -> dict[int, float]:
        """The share of equal words, for each earlier segment where it reaches the threshold."""
        shared = Counter(chain.from_iterable(self._where.get(word, ()) for word in words))
        enough = self.threshold * len(words) - 1e-6  # too few words, whatever the other one has
        ratios = {}
        for number, count in shared.items():
            if count >= enough:
                index = number - self._dropped
                ratio = count / max(len(self._history[index][2]), len(words))
                if ratio >= self.threshold:
                    ratios[index] = ratio
        return ratios

    def _bag(self, text: str) -> int:
        """The letters of *text* without their order, as bits: one for the first "a", one for the second.

        The bits two texts share are the letters they share, which ``SequenceMatcher`` cannot exceed.
        """
        # Many different letters: forget those that are gone. The history can fill half of this at most.
        if len(self._slots) > max(MAX_SLOTS, 2 * HISTORY * self.window_chars):
            self._slots.clear()
            self._history = [(*prior[:3], self._bits(prior[1])) for prior in self._history]
        return self._bits(text)

    def _bits(self, text: str) -> int:
        seen: dict[str, int] = {}
        bits = bytearray((len(self._slots) + len(text)) // 8 + 1)
        for letter in text:
            seen[letter] = count = seen.get(letter, 0) + 1
            slot = self._slots.setdefault((letter, count), len(self._slots))
            bits[slot // 8] |= 1 << slot % 8
        return int.from_bytes(bits, "little")

    def _letter_ratio(
        self, text: str, places: dict[str, int], prior: str, bound: float, best: float, full: bool
    ) -> float:
        """Similarity by letters, or 0.0 when an upper bound shows it cannot matter.

        *places* starts empty for a new segment and is filled when it is needed first.
        """
        if full:
            self._budget -= len(prior) + len(text)
        if bound < self.threshold or bound <= best:
            return 0.0
        if full:
            self._budget -= len(prior) * len(text)
        elif self._recent_budget <= 0 or self._letters.work >= ALL_WORK:
            return 0.0
        if not places:
            places.update(_letter_places(text))
        bound = 2 * _letters_in_order(places, len(text), prior) / (len(prior) + len(text))
        if bound < self.threshold or bound <= best:
            return 0.0
        if not full:
            self._recent_budget -= len(prior) * len(text)
        self._letters.set_seqs(prior, text)
        try:
            return self._letters.ratio()
        except _TooSlow:
            self.weaker_check = True
            return 0.0

    def result(self) -> dict:
        """Return JSON-serializable guard state for CLI and MCP integrations.

        ``weaker_check`` is True when the text was too long to compare all of it letter by letter.
        """
        return {
            "text": self.output,
            "loop_detected": self.loop_detected,
            "match": asdict(self.match) if self.match else None,
            "weaker_check": self.weaker_check,
        }


def guard_stream(
    chunks: Iterable[str],
    *,
    threshold: float = 0.82,
    window_chars: int = 150,
) -> Iterator[str]:
    """Convenience wrapper yielding guarded chunks from any text iterator."""
    return RepetitionGuard(threshold=threshold, window_chars=window_chars).feed(chunks)


def guard_text(
    text: str,
    *,
    threshold: float = 0.82,
    window_chars: int = 150,
) -> tuple[str, bool]:
    """Guard complete text while exercising the same streaming implementation."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    guard = RepetitionGuard(threshold=threshold, window_chars=window_chars)
    output = "".join(guard.feed([text]))
    return output, guard.loop_detected


def _letter_places(text: str) -> dict[str, int]:
    """For each letter, the places where it occurs, as the bits of one number."""
    places: dict[str, int] = {}
    for index, letter in enumerate(text):
        places[letter] = places.get(letter, 0) | 1 << index
    return places


def _letters_in_order(places: dict[str, int], length: int, other: str) -> int:
    """How many letters two texts share in the same order (longest common subsequence).

    ``SequenceMatcher`` never matches more than this. One step per letter of *other*: Hyyro's
    bit-parallel method, where every 0 left in the row is one shared letter.
    """
    full = row = (1 << length) - 1
    for letter in other:
        hits = row & places.get(letter, 0)
        row = ((row + hits) | (row - hits)) & full
    return length - row.bit_count()


def _normalize(segment: str) -> str:
    without_prefix = _LIST_PREFIX.sub("", segment.strip().lower())
    return " ".join(_WORD.findall(without_prefix))

