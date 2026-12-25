import logging
import random
import subprocess
import sys
from difflib import SequenceMatcher
from pathlib import Path

import pytest

from all41n14lla.guard import RepetitionGuard, _normalize, guard_text

FIXTURE = Path(__file__).parent / "fixtures" / "near-duplicate-list.txt"


def test_near_duplicate_list_fixture_is_cut(caplog) -> None:
    text = FIXTURE.read_text()
    guard = RepetitionGuard()

    with caplog.at_level(logging.WARNING):
        output = "".join(guard.feed(_small_chunks(text, 17)))

    assert guard.loop_detected
    assert guard.match is not None
    assert guard.match.repeated_segment == "1. The Daily Grind"
    assert "Let me think of fresh names" in output
    assert output.count("The Daily Grind") == 1
    assert "Repetition guard stopped output" in caplog.text


def test_warning_log_carries_no_raw_text(caplog) -> None:
    text = FIXTURE.read_text()
    guard = RepetitionGuard()

    with caplog.at_level(logging.DEBUG):
        "".join(guard.feed(_small_chunks(text, 17)))

    assert guard.loop_detected and guard.match is not None
    records = [r for r in caplog.records if r.name == "all41n14lla.guard"]
    assert len(records) == 1
    logged = records[0].getMessage()
    assert "Daily Grind" not in logged
    assert not any(isinstance(arg, str) for arg in records[0].args)
    assert str(guard.match.position) in logged
    assert f"{guard.match.similarity:.3f}" in logged
    assert str(len(guard.match.repeated_segment)) in logged
    assert str(len(guard.match.prior_segment)) in logged
    # The raw segments stay available to the caller, in the returned result only.
    match = guard.result()["match"]
    assert match["repeated_segment"] == "1. The Daily Grind"
    assert "Daily Grind" in match["prior_segment"]


def test_genuinely_non_repetitive_long_response_is_not_cut() -> None:
    text = " ".join(
        f"Section {index} describes a distinct event involving subject {index * 17} in place {index * 31}."
        for index in range(1, 33)
    )
    output, detected = guard_text(text)
    assert not detected
    assert output == text


def test_legitimate_numbered_structure_is_not_cut() -> None:
    lines = [
        "1. Sunrise Roasters serves single-origin pour-overs from a converted garage.",
        "2. Marisol's Cafe specializes in Cuban espresso and pastelitos.",
        "3. The Tinker's Cup roasts its own beans on-site every Tuesday.",
        "4. Blackbird Coffee runs a rotating guest-roaster program each month.",
        "5. Harbor Grounds overlooks the pier and only opens at dawn.",
        "6. Copper Kettle Coffee focuses on siphon brewing demonstrations.",
        "7. The Quiet Bean is a no-wifi, conversation-only coffeehouse.",
        "8. Nomad Roasters sources exclusively from women-owned farms.",
    ]
    text = "\n".join(lines) + "\n"
    output, detected = guard_text(text)
    assert not detected
    assert output == text


def test_immediate_short_exact_repeat_is_cut() -> None:
    repeated = "This short sentence repeats immediately. "
    guard = RepetitionGuard(window_chars=40)
    output = "".join(guard.feed([repeated, repeated]))
    assert guard.loop_detected
    assert output == repeated


def _small_chunks(text: str, size: int) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)]


def _plainly(pieces: list[str], threshold: float) -> tuple[int, float, str] | None:
    """What the guard must find, written without any short cut: (piece, similarity, prior)."""
    history: list[tuple[str, str]] = []
    for number, piece in enumerate(pieces):
        text = _normalize(piece)
        if len(text) < 12:
            continue
        text = text[-150:]
        best, best_prior = 0.0, ""
        for prior_piece, prior in history[-200:]:
            words, prior_words = set(text.split()), set(prior.split())
            ratio = max(len(words & prior_words) / max(len(words), len(prior_words)),
                        SequenceMatcher(None, prior, text, autojunk=False).ratio())
            if ratio > best:
                best, best_prior = ratio, prior_piece
        if best >= threshold:
            return number, best, best_prior.strip()
        history.append((piece, text))
    return None


def test_the_short_cuts_change_no_answer() -> None:
    """250 texts of prose, tables, logs, code and lines that nearly repeat."""
    r = random.Random(3)
    # No ends of sentences in it, so that one piece is one segment.
    vocabulary = (FIXTURE.read_text() + Path(__file__).read_text()).translate({ord(c): None for c in ".!?"}).split()
    makers = [
        lambda: " ".join(r.choices(vocabulary, k=r.randint(3, 30))),
        lambda: " | ".join(f"{r.uniform(0, 999):.2f}".replace(".", ",") for _ in range(r.randint(3, 9))),
        lambda: f"{r.choice(['open', 'close', 'read'])} port {r.randint(1, 9999)} on {r.choice(vocabulary)}",
        lambda: "".join(r.choices("ab", k=r.randint(12, 90))),
        lambda: "".join(r.choices("äöüßéнет部署 xyz", k=r.randint(12, 60))),
    ]
    found = 0
    for number in range(250):
        maker = makers[number % 5]
        pieces = [maker() + "\n" for _ in range(r.randint(2, 40))]
        for _ in range(number % 3):
            near = list(r.choice(pieces).strip())
            for _ in range(r.randint(0, 12)):
                near[r.randrange(len(near))] = r.choice("abc 123")
            pieces.append("".join(near) + "\n")
        if number % 4 == 0:  # the same words in another order, and one new
            words = [*r.choice(pieces).split(), "new"]
            pieces.append(" ".join(r.sample(words, k=len(words))) + "\n")
        threshold = r.choice([0.6, 0.82, 0.95])
        guard = RepetitionGuard(threshold=threshold)
        kept = list(guard.feed(pieces))
        expected = _plainly(pieces, threshold)
        assert guard.loop_detected is (expected is not None), pieces
        if expected:
            found += 1
            assert (len(kept), guard.match.similarity, guard.match.prior_segment) == expected, pieces
    assert 50 < found < 200


def test_the_same_words_in_another_order_are_a_repeat() -> None:
    first = "alpha bravo charlie delta echo foxtrot\n"
    guard = RepetitionGuard()
    assert list(guard.feed([first, "foxtrot golf echo delta bravo alpha charlie\n"])) == [first]
    assert guard.match.similarity == 6 / 7


def test_a_loop_is_still_caught_when_the_full_check_has_ended(monkeypatch) -> None:
    from all41n14lla import guard

    monkeypatch.setattr(guard, "FULL_WORK", 0)
    checker = RepetitionGuard()
    list(checker.feed(["Retrying request 4821 now\n", "Retrying request 4822 now\n"]))
    assert checker.loop_detected and checker.weaker_check


def test_many_different_letters_stop_nothing(monkeypatch) -> None:
    """The table of letters is made anew when it is full. A line from before that is still found."""
    from all41n14lla import guard

    monkeypatch.setattr(guard, "MAX_SLOTS", 1)
    letters = [chr(c) for c in range(0x3400, 0x9FFF)]
    lines = ["".join(letters[i:i + 12]) + "\n" for i in range(0, 850 * 12, 12)]  # the last clearing is at line 803
    checker = RepetitionGuard(window_chars=12)
    bits, calls = checker._bits, []
    monkeypatch.setattr(checker, "_bits", lambda text: calls.append(text) or bits(text))
    kept = list(checker.feed([*lines, lines[750][:11] + "x\n"]))
    assert len(kept) == len(lines) and checker.match.similarity == 22 / 24
    assert len(checker._slots) <= 2 * 200 * 12 + 12 and len(calls) < 2 * len(lines)


def test_one_pair_that_takes_too_long_is_stopped(monkeypatch) -> None:
    from all41n14lla import guard

    letters = random.Random(1)
    line = "".join(letters.choices("ab", k=1000))
    lines = [line + "\n", "".join(c if letters.random() > 0.1 else "b" for c in line) + "\n"]
    for limit, found in ((guard.LAST_WORK, True), (100_000, False)):
        monkeypatch.setattr(guard, "LAST_WORK", limit)
        checker = RepetitionGuard(window_chars=1000)
        list(checker.feed(lines))
        assert checker.loop_detected is found and checker.weaker_check is not found
    assert checker._letters.work < 2 * 100_000 + 1000 * 1000


def test_the_widest_window_is_quick() -> None:
    script = (
        "from all41n14lla import guard\n"
        "letters = [chr(c) for c in range(0x3400, 0x2FA1F) if chr(c).isalnum()]\n"
        "for width in (500, guard.MAX_WINDOW_CHARS):\n"
        "    numbers = iter(range(10**9))\n"
        "    lines = [''.join(letters[next(numbers) % len(letters)] for _ in range(width)) for _ in range(330_000 // width)]\n"
        "    checker = guard.RepetitionGuard(window_chars=width)\n"
        "    list(checker.feed(['\\n'.join(lines)]))\n"
        "text = ''.join(sorted('ab' * (guard.MAX_WINDOW_CHARS // 2), key=lambda _: hash(str(next(numbers)))))\n"
        "list(guard.RepetitionGuard(window_chars=guard.MAX_WINDOW_CHARS).feed([text + '\\n', text[::-1] + '\\n'] * 5))\n"
    )
    subprocess.run([sys.executable, "-c", script], timeout=30, check=True)
    for width in (0, 2001):
        with pytest.raises(ValueError, match="between 1 and 2000"):
            RepetitionGuard(window_chars=width)


@pytest.mark.parametrize("line", [
    "''.join(sorted('ab' * 75, key=lambda _: r.random()))",
    "''.join(sorted('a' * 55 + 'b' * 95, key=lambda _: r.random()))",
    "''.join(r.choices('ab ', k=150))",
    "''.join(r.choices('abcdefgh', weights=[20] + [1] * 7, k=150))",
    "f'x y z {r.getrandbits(60):015x}'",
    "f'{r.getrandbits(48):012x}'",
    "''.join(chr(r.randint(0x4e00, 0x9fff)) for _ in range(12))",
    "chr(0x4e00 + next(numbers) % 20_000) * 40",
])
def test_1_mb_made_to_be_slow_is_quick(line) -> None:
    """Counts the slow work, so a slow machine cannot fail it. The time limit is far above what it needs."""
    script = (
        "import random\n"
        "from all41n14lla import guard\n"
        "r, numbers = random.Random(1), iter(range(10**9))\n"
        "text = ''\n"
        f"while len(text.encode()) < 1_000_000: text += ''.join({line} + '\\n' for _ in range(500))\n"
        "checker = guard.RepetitionGuard()\n"
        "list(checker.feed([text]))\n"
        "assert checker.weaker_check and not checker.loop_detected\n"
        "assert checker._letters.work < guard.ALL_WORK + 1_000_000, checker._letters.work\n"
        "assert len(checker._slots) < guard.MAX_SLOTS + 200 and len(checker._where) < 200 * 150\n"
    )
    subprocess.run([sys.executable, "-c", script], timeout=20, check=True)
