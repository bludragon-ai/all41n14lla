"""Predator — devour a path to gain what it knows. Consent-scoped, by construction.

In the episode, Predator eats only what the protagonist chooses to eat, and each meal is
confirmed as an ability gained. Here: point it at ONE path, it analyzes and PROPOSES; nothing is
written until you accept. That is not a safety feature bolted on — it is the product:
install → auto-ingest-everything is the anti-pattern this exists to prevent.

v1 is deterministic and explainable — no model in the loop, so the proposal is reproducible and
the tests can pin it:
- markdown: the title + first paragraph becomes a concept candidate; every line that starts
  with never / always / must not / do not becomes a constraint candidate.
- code: the module docstring or leading comment block becomes a concept candidate.
- everything else (binaries, data, generated dirs) is skipped and counted, not read.
Every written node carries `source` (relative path) and `source_hash` (sha256 of the file), so
"where did this come from?" is answered by the file itself. A file already devoured, unchanged,
is not proposed again.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from all41n14lla.engine.nodes import MemoryNode, NodeType, read_file
from all41n14lla.engine.storage import (
    Storage,
    default_db_path,
    folder_for,
    index_link_out,
    inside_vault,
)
from all41n14lla.erase import iter_nodes
from all41n14lla.reincarnate import act_tags

TEXT_EXT = {".md", ".markdown", ".txt", ".rst", ".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".sh", ".rb"}
CODE_EXT = TEXT_EXT - {".md", ".markdown", ".txt", ".rst"}
SKIP_DIRS = {".git", "node_modules", "dist", "build", ".venv", "venv", "__pycache__", ".next",
             ".expo", "target", ".cache", ".idea", ".vscode", "coverage", ".tox", ".mypy_cache", ".ruff_cache"}
MAX_FILES = 200
MAX_BYTES = 200_000
MEAL_LINKS = 1000  # ids the episode of one meal may list, so that its front matter stays readable
CONCEPT_CAP = 600
RULE_CAP = 300
_RULE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?(?:\*\*)?(never|always|must not|must never|do not|don't|do NOT)\b", re.IGNORECASE)
# Characters a terminal acts on instead of showing: C0 and C1 controls (ESC included), the marks
# that reorder text, and all that take no room: soft hyphens, zero-width spaces, fillers, the invisible
# tag letters and the extra selectors. Any of them could hide words from the reader, and a model still
# reads them. Two stay where writing needs them, one at a time: a joiner between two characters beyond
# ASCII (Persian, Hindi, a family of pictures) and a selector after a sign or a digit (a heart, a keycap).
_UNSEEN = re.compile(
    "[\x00-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b\u200e\u200f\u2028-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0d\ufeff\uffa0\ufff9-\ufffb\U000e0000-\U000e0fff]"
    "|(?<![^\x00-\x7f\u200c\u200d])[\u200c\u200d]|[\u200c\u200d](?![^\x00-\x7f\u200c\u200d])"
    "|(?<![^\\s\u200c\u200d\ufe0e\ufe0f])[\ufe0e\ufe0f]|(?<=[^\\W\\d_])[\ufe0e\ufe0f]|[\ufe0e\ufe0f](?=[\ufe0e\ufe0f])"
)
_HEADING = re.compile(r"^#{1,3}\s+(.*)$")


@dataclass(frozen=True)
class Candidate:
    kind: NodeType
    content: str
    tags: tuple[str, ...]
    source: str       # path relative to the devoured root (or the file name for a single file), as shown
    source_hash: str  # sha256 of the whole source file
    where: str        # human locator, e.g. "README.md:12"

    @property
    def skill(self) -> str:
        if self.kind is NodeType.CONSTRAINT:
            return f"{Path(self.source).name} · rule"
        return self.tags[-1]


@dataclass
class Analysis:
    root: Path
    candidates: list[Candidate] = field(default_factory=list)
    files_read: int = 0
    files_skipped: int = 0
    links_refused: int = 0  # the part of files_skipped that was links
    already_devoured: int = 0
    truncated: bool = False


def visible(text: str, keep: str = "") -> str:
    """*text* without the characters that could hide part of it. Tabs and line ends become spaces."""
    while True:  # what goes can leave a joiner or a selector without its neighbour
        clean = _UNSEEN.sub(lambda m: m[0] if m[0] in keep else " " if m[0].isspace() else "", text)
        if clean == text:
            return clean
        text = clean


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _iter_files(root: Path, on_skip: Callable[[Path], None] | None = None):
    """Yield the regular files under *root*, never leaving it.

    A symlink is never followed: a link inside the root can point anywhere on disk, and the
    consent given was for the root, not for whatever it links to. Links are reported through
    *on_skip* (once per link) so the caller can count them. As a second gate, every yielded
    path must still resolve to somewhere inside the resolved root.
    """
    if root.is_symlink():
        if on_skip:
            on_skip(root)
        return
    if root.is_file():
        yield root
        return
    real_root = root.resolve()
    for p in sorted(root.rglob("*")):
        parents = p.relative_to(root).parts[:-1]
        if any(part in SKIP_DIRS or part.startswith(".") and part not in {".", ".."} for part in parents):
            continue
        ancestor = root
        through_link = False
        for part in parents:
            ancestor = ancestor / part
            if ancestor.is_symlink():
                through_link = True  # the link itself was already reported
                break
        if through_link:
            continue
        if p.is_symlink():
            if on_skip:
                on_skip(p)
            continue
        if not p.resolve().is_relative_to(real_root):
            if on_skip:
                on_skip(p)
            continue
        if not p.name.startswith(".") and p.is_file():
            yield p


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        m = _HEADING.match(line)
        if m:
            return m.group(1).rstrip().rstrip("#").strip()
    return fallback


def _first_paragraph(text: str) -> str:
    body: list[str] = []
    started = False
    for line in text.splitlines():
        s = line.strip()
        if not started:
            if not s or s.startswith(("#", "---", "[!", "<", "![")):
                continue
            started = True
        if started:
            if not s:
                break
            if s.startswith("#"):
                break
            body.append(s)
    return " ".join(body)


def _docstring(text: str, ext: str) -> str:
    if ext == ".py":
        m = re.match(r'(?:#[^\n]*\n|\s)*[rub]*("""|\'\'\')(.*?)\1', text, re.DOTALL)
        if m:
            return " ".join(m.group(2).split())
    lines: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("#!", "# -*-")):
            continue
        if s.startswith(("#", "//", "/*", "*", "--")):
            lines.append(s.lstrip("#/* -").strip())
        elif lines or s:
            break
    return " ".join(x for x in lines if x)


def _relative(root: Path, p: Path) -> str:
    return p.name if root.is_file() else str(p.relative_to(root))


def analyze(root: Path, existing_hashes: set[str] | None = None, max_files: int = MAX_FILES) -> Analysis:
    """Read one path and propose memories. Reads text only; writes nothing.

    A folder that is itself a link is walked: the owner named it. Links beneath it, and a link
    to a single file, are counted as skipped and never read.
    """
    given = root.expanduser()
    if not given.exists():
        raise FileNotFoundError(given)
    if given.is_symlink() and not given.is_dir():
        return Analysis(root=given.absolute(), files_skipped=1, links_refused=1)
    root = given.resolve()
    existing_hashes = existing_hashes or set()
    a = Analysis(root=root)

    def _count_skip(p: Path) -> None:
        a.files_skipped += 1
        a.links_refused += p.is_symlink()

    for p in _iter_files(root, _count_skip):
        if a.files_read >= max_files:
            a.truncated = True
            break
        ext = p.suffix.lower()
        try:
            raw = read_file(p, MAX_BYTES) if ext in TEXT_EXT else None
        except (OSError, ValueError):
            raw = None
        if raw is None:
            a.files_skipped += 1
            continue
        digest = _sha(raw)
        if digest in existing_hashes:
            a.already_devoured += 1
            continue
        try:
            # Cleaned before anything is cut from it: what is shown is what gets written.
            text = visible(raw.decode("utf-8"), keep="\r\n")
        except UnicodeDecodeError:
            a.files_skipped += 1
            continue
        a.files_read += 1
        # The name goes into the note and recall shows it, so it is the name the owner saw.
        shown = visible(_relative(root, p))
        if ext in CODE_EXT:
            doc = _docstring(text, ext)
            if doc:
                a.candidates.append(Candidate(NodeType.CONCEPT, f"{shown}: {doc[:CONCEPT_CAP]}",
                                              ("devoured", "code", visible(p.name)), shown, digest, f"{shown}:1"))
            continue
        title = _title(text, visible(p.stem))
        para = _first_paragraph(text)
        if para:
            a.candidates.append(Candidate(NodeType.CONCEPT, f"{title} — {para[:CONCEPT_CAP]}",
                                          ("devoured", "doc", visible(p.name)), shown, digest, f"{shown}:1"))
        for i, line in enumerate(text.splitlines(), 1):
            if _RULE.match(line):
                rule = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?", "", line).strip().strip("*")
                if len(rule) < 12:
                    continue
                # A tag pulls a rule into recall, so none may come from the file name.
                tags = ("devoured", "rule", *act_tags(rule))
                a.candidates.append(Candidate(NodeType.CONSTRAINT, rule[:RULE_CAP], tags, shown, digest, f"{shown}:{i}"))
    return a


def existing_source_hashes(vault: Path) -> set[str]:
    return {node.source_hash for node in iter_nodes(vault) if node.source_hash}


def consume(vault: Path, analysis: Analysis, accept: list[int] | None, say: Callable[[str], None] = print) -> list[MemoryNode]:
    """Write the accepted candidates (1-based indexes; None = all) with provenance, plus one
    episode that records the meal. Returns the nodes written (episode last)."""
    chosen = analysis.candidates if accept is None else [analysis.candidates[i - 1] for i in accept]
    if not chosen:
        return []
    for kind in {c.kind for c in chosen} | {NodeType.EPISODE}:  # all of it before the first write
        if not inside_vault(vault, vault / folder_for(kind) / "new.md"):
            raise ValueError(f"Unsafe path outside vault: {folder_for(kind)}/ is a link. Nothing written.")
    refused = index_link_out(default_db_path(vault))
    if refused:
        raise ValueError(f"{refused} Nothing written.")
    written: list[MemoryNode] = []
    for c in chosen:
        node = MemoryNode(type=c.kind, content=c.content, tags=list(c.tags), links=[],
                          source=c.source, source_hash=c.source_hash)
        node.write(vault / folder_for(c.kind) / f"{node.id}.md")
        written.append(node)
        say(f"《Confirmed.》 {'Skill' if c.kind is NodeType.CONSTRAINT else 'Knowledge'} [{c.skill}] devoured · {c.where}")
    when = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    episode = MemoryNode(type=NodeType.EPISODE,
                         content=f"Devoured {analysis.root} {when}: {len(written)} memories from {analysis.files_read} files.",
                         tags=["devour", "predator"], links=[n.id for n in written[:MEAL_LINKS]])
    episode.write(vault / folder_for(NodeType.EPISODE) / f"{episode.id}.md")
    with Storage(default_db_path(vault)) as storage:
        for n in [*written, episode]:
            storage.upsert_node(n)
        storage.increment_edges([n.id for n in written])
    return [*written, episode]


def parse_accept(value: str | None, total: int) -> list[int] | None:
    """'all' → None (everything); '1,3,5' → [1,3,5]; validates range."""
    if value is None or value.strip().lower() == "all":
        return None
    picks: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            picks.extend(range(int(lo), int(hi) + 1))
        else:
            picks.append(int(part))
    bad = [i for i in picks if i < 1 or i > total]
    if bad:
        raise ValueError(f"no such candidate(s): {bad} (1–{total})")
    return sorted(set(picks))
