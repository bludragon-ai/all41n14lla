"""Verifiable erasure — forget by source, and get a receipt.

The fourth governance question: *can you prove you deleted it?*
Right-to-erasure is a request someone has to ANSWER, not just perform. So every forget — by id
or by source — removes the file and the index rows, then writes a receipt into
`<vault>/.all41n14lla/erasures/`: what was deleted (ids + a hash of each content, so the receipt
can vouch for what went without keeping it), how many, when, and a re-scan of the vault proving
zero remain for that source. The receipt is plain JSON on your disk, like everything else.

A note that is a link is not read, so only its index rows go. The receipt says which linked
file was left in place, or that the link leads to no file. A file inside the vault that holds the
same note is a copy like any other: it goes, and the caller says so (`deleted_too`).

What cannot be read can still hold the note. The receipt names it, and the erasure is not finished.

A receipt is never changed. When `reconcile` later clears an index that was busy, it writes a
follow-up record next to the receipts it settles.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
import shlex
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from all41n14lla.engine.nodes import MemoryNode, NodeType, front_matter, read_file
from all41n14lla.engine.storage import (
    Storage,
    default_db_path,
    inside_vault,
    leads_nowhere,
    link_of,
    link_out,
    why_not,
)
from all41n14lla.shown import visible

logger = logging.getLogger(__name__)


def not_scrubbed(problem: str) -> str:
    """What to say when `Storage.finish_erasure` answered with *problem*."""
    return f"The memory is deleted, but its text may still be in the index files, because {problem}"


@dataclass
class Receipt:
    when: str
    vault: str
    source: str | None            # the source pattern erased, or None for an id-based forget
    deleted: list[dict] = field(default_factory=list)   # {id, type, source, content_sha256, path}
    count: int = 0
    remaining_after_rescan: int = 0
    remaining: list[str] = field(default_factory=list)  # the files and index entries that are left
    unread: list[str] = field(default_factory=list)  # files and folders that could not be read: they may hold a copy
    index_scrubbed: bool = False  # False: the files are gone, but their text may still sit in the index files
    scrub_problem: str | None = None  # why the index files were not scrubbed, or None when they were
    linked_files_left: list[dict] = field(default_factory=list)  # {id, path, link, gone}: only the index rows went
    linked_not_checked: list[str] = field(default_factory=list)  # ids: --source cannot read a linked note's source
    path: str = ""                # where this receipt was written

    def unfinished(self) -> str | None:
        """Why this erasure is not finished, in words for the caller, or None when it is."""
        said = []
        if self.remaining_after_rescan:
            said.append(f"{self.remaining_after_rescan} remain after rescan: {', '.join(self.remaining)}.")
        if self.unread:
            said.append(f"A copy may be left, because this cannot be read: {', '.join(self.unread)}.")
        if self.scrub_problem and said:
            said.append(f"The text may still be in the index files too, because {self.scrub_problem}")
        elif self.scrub_problem:
            said.append(not_scrubbed(self.scrub_problem))
        return " ".join(said) or None

    def left_in_place(self) -> str | None:
        """What a forget of a linked note did not delete, in words for the caller."""
        there = [left["link"] for left in self.linked_files_left if not left["gone"]]
        gone = [left["link"] for left in self.linked_files_left if left["gone"]]
        said = []
        if there:
            said.append(
                "A note that is a link loses only its index entry. The linked file was left in place "
                f"and can still hold the text. Link: {', '.join(there)}"
            )
        if gone:
            said.append(
                "This link leads to no file now. If the file was moved, or its disk is not connected, "
                "it can still hold the text. "
                f"Link: {', '.join(gone)}"
            )
        return " ".join(said) or None


def _content_sha(node: MemoryNode) -> str:
    return hashlib.sha256(node.content.encode("utf-8")).hexdigest()


def _matches(node_source: str | None, pattern: str) -> bool:
    if not node_source:
        return False
    p = pattern.strip().rstrip("/")
    # Also the name as every list shows it: a note from 0.2.3 can hold a character in it that nobody sees.
    return any(name == p or name.startswith(p + "/") or fnmatch.fnmatch(name, p)
               for name in (node_source, visible(node_source)))


# What an editor or a sync tool leaves of a note: x.md~, #x.md#, .x.md.swp, x.md.~1~, x.md.bak, x.MD. Not x.mdx.
_LEFTOVER = re.compile(r"\.md(?![a-z0-9])", re.IGNORECASE)


def iter_nodes(vault: Path, unread: list[Path] | None = None, broken: list[Path] | None = None):
    """Every note in the vault, wherever it is.

    Adds the files and folders that cannot be read to *unread*. *broken* gets the files that are no
    note, and what an editor left of one. A link is neither: it is not read.
    """
    def cannot_read(exc: OSError) -> None:
        if unread is not None and not isinstance(exc, FileNotFoundError):
            unread.append(Path(exc.filename))

    receipts = _erasures(vault).parts[-2:]
    for folder, folders, names in os.walk(vault, onerror=cannot_read):
        folders.sort()
        if not os.access(folder, os.X_OK):  # it lists its names and lets nobody in
            cannot_read(PermissionError(13, "Permission denied", folder))
            continue
        for path in (Path(folder, name) for name in sorted(names)):
            if not inside_vault(vault, path, indexed=False):
                # A receipt is named after its source, "...-notes.md.json". It is ours, not what an editor left. A backup
                # of the vault inside the vault has receipts too.
                ours = path.suffix == ".json" and Path(folder.casefold()).parts[-2:] == receipts
                if broken is not None and not ours and _LEFTOVER.search(path.name) and not os.path.islink(path):
                    broken.append(path)
                continue
            try:
                yield MemoryNode.from_file(path)
            except OSError as exc:
                exc.filename = str(path)
                cannot_read(exc)
            except ValueError as exc:  # a stray markdown file must never stop an erasure
                logger.debug("skipping %s", exc)
                if broken is not None:
                    broken.append(path)


_SAID = r"""%s["'\s]*[:=]["'\s]*"""  # YAML, JSON or TOML
_FIELD = r"(?:\A|[\n{,])[^\w\n{,]*" + _SAID
_SOURCE = re.compile(_FIELD % "source" + r"""([^"'\n]+)""")
_ESCAPE = re.compile(r"\\[xuU\n]")  # it can spell any text


def _broken_copies(files: list[Path], ids: set[str], source: str | None = None) -> tuple[list[Path], list[Path]]:
    """Those of *files* that are a broken copy of one of *ids* or from *source*, and those that may be one.

    They are no notes, so their front matter must tell. When that is broken too, a plain ``id:`` or
    ``source:`` field still does. With the id or the start of the source anywhere else in there, or an
    escape, a file may be a copy. A page that only mentions or links to the id is none.
    """
    fields_with = [re.compile(_FIELD % "id" + re.escape(ident) + r"(?![\w-])") for ident in ids]
    # Without backslashes, because JSON may write a / as \/.
    plain_ids = [re.escape(ident.replace("\\", "")) + r"(?![\w-])" for ident in ids]
    words = [re.compile(r"(?<![\w-])" + ident) for ident in plain_ids]
    said = [re.compile(_SAID % "id" + ident) for ident in plain_ids]
    if source:  # whatever matches a pattern starts with the text before its first wildcard
        start = re.escape(re.split(r"[*?[]", source.strip().rstrip("/"))[0].replace("\\", ""))
        words.append(re.compile(start))
        said.append(re.compile(_SAID % "source" + start))
    plain = all(name.isascii() for name in (*ids, source or ""))
    copies: list[Path] = []
    maybe: list[Path] = []
    for path in files:
        try:
            data = read_file(path)
        except (FileNotFoundError, ValueError):  # gone by now, or a pipe: it holds no text
            continue
        except OSError:
            maybe.append(path)
            continue
        text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        written, fields = front_matter(text)
        raw = fields == {} and b"\0" in data
        if raw:
            # Vim's .x.md.swp holds the lines of the note, the last one first, with a zero byte after each. In front
            # of them can be a rest of older text. An editor may also have saved the note in UTF-16 or UTF-32.
            # With a byte lost in the middle of a name none of those holds all of it, but the text without zero bytes does.
            wide = [data.decode(f"utf-{size}-{order}e", "replace") for size in (16, 32) for order in "lb"]
            written = text = "\n".join([text.replace("\0", "\n"), text.replace("\0", ""), *wide])
        if fields:
            is_copy = fields["id"] in ids
            sources = [fields["source"]]
        else:
            is_copy = any(field.search(text) for field in fields_with)
            sources = _SOURCE.findall(written)
        if is_copy or (source and any(_matches(name.strip(), source) for name in sources)):
            copies.append(path)
        elif not plain and "\ufffd" in written:
            # An older encoding lost its letters outside ASCII. So does a file with zero bytes, because it is read as UTF-32 too.
            maybe.append(path)
        elif raw or fields is None:
            spelled = written.replace("\\", "")
            shown = visible(spelled, keep="\n")  # the name may be given as the lists show it
            ways = (spelled, shown, " ".join(shown.split()))  # and YAML folds a long one over two lines
            clues = said if raw else words
            if any(clue.search(way) for clue in clues for way in ways) or (not raw and _ESCAPE.search(written)):
                maybe.append(path)
    return copies, maybe


def find_by_source(vault: Path, pattern: str, unread: list[Path] | None = None) -> list[MemoryNode]:
    """The notes from *pattern*. Adds to *unread* what cannot be read and may be one more."""
    broken: list[Path] = []
    found = [n for n in iter_nodes(vault, unread, broken) if _matches(n.source, pattern)]
    if unread is not None:
        copies, maybe = _broken_copies(broken, set(), pattern)
        unread += copies + maybe
    return found


def same_ids(vault: Path, nodes: list[MemoryNode]) -> list[MemoryNode]:
    """The notes an `erase` of *nodes* deletes besides them, because they hold one of the same ids."""
    ids, paths = {node.id for node in nodes}, {node.path for node in nodes}
    return [node for node in iter_nodes(vault) if node.id in ids and node.path not in paths]


def look_for(vault: Path, ident: str) -> tuple[list[MemoryNode], bool]:
    """The copies of a note, and whether a file that cannot be read or is broken may be one more."""
    unread: list[Path] = []
    broken: list[Path] = []
    copies = [node for node in iter_nodes(vault, unread, broken) if node.id == ident]
    return copies, bool(unread or any(_broken_copies(broken, {ident})))


_PLAIN_ID = re.compile(r"[A-Za-z0-9_.:@+-]+")


def exactly(vault: Path, ident: str) -> str | None:
    """The command that deletes the note with exactly this id, or None when it is not safe to paste."""
    # A hostile file picks its own id. Quotes do not hold in every shell, and "-y" would be read as an
    # option: so only a plain id, and it comes last, after "--".
    command = f"all41n14lla forget --exact --vault {shlex.quote(str(vault))} -- {ident}"
    return command if _PLAIN_ID.fullmatch(ident) and command.isprintable() else None


def owners_rule(vault: Path, ident: str, kind: str, linked: bool, copies: list[MemoryNode]) -> str | None:
    """Why the agent may not forget this note, or None when it may.

    Any copy counts, because a forget deletes them all: a file with the same id must not open the way
    to the owner's rule. Of a linked note, or one without a file, only its type in the index is known.
    """
    rules = [node for node in copies if node.type is NodeType.CONSTRAINT]
    unknown = kind == NodeType.CONSTRAINT.value and (linked or not copies)
    if not unknown and all(node.source == "mcp" for node in rules):
        return None
    said = "This is one of the owner's rules, so only the owner can delete it"
    command = exactly(vault, ident)
    if command:
        return f"{said}, with this command: {command}"
    names = ", ".join(repr(str(node.path)) for node in copies) or "its file"
    return f"{said}. Its id is not safe to type in a terminal, so delete {names} by hand and run `all41n14lla reconcile`."


def index_unusable(exc: sqlite3.Error) -> str:
    """What to say when the index failed before anything was deleted."""
    return f"Nothing was deleted. The index files cannot be used, because {why_not(exc)}"


def receipts_link_out(vault: Path) -> str | None:
    """Why no receipt may be written, or None."""
    return link_out(vault, _erasures(vault))


def link_entry_goes(note: Path, copies: list[Path]) -> str:
    """What a forget does to the linked note *note* itself, when it deletes *copies*."""
    if leads_nowhere(note):
        return "This note is a link that leads to no file. Its index entry goes."
    if any(_same_file(copy, note) for copy in copies):
        return "This note is a link. Its index entry goes."
    return "This note is a link: only its index entry goes, the linked file stays."


def what_a_link_loses(note: Path, copies: list[Path]) -> str:
    """What a forget of the linked note *note* will delete, in words for the question before it."""
    said = link_entry_goes(note, copies)
    if copies:
        said += f" In the vault itself, this is deleted too, because it holds the same id: {_names(copies)}"
    return said


def deleted_too(copies: list[Path]) -> str | None:
    """Which of *copies* went with a linked note, in words for the caller."""
    gone = [copy for copy in copies if not copy.exists()]
    return f"Deleted too, because it held the same id: {_names(gone)}" if gone else None


def _names(paths: list[Path]) -> str:
    return ", ".join(str(path) for path in paths)


def same_place(one: Path, other: Path) -> bool:
    """One entry on the disk, however it is spelled: some disks ignore letter case, or how an accent is written.

    A link and its file are two entries, and so are two hard links: then the folder lists both names.
    """
    if one == other:
        return True
    spelled = {unicodedata.normalize("NFC", path.name).casefold() for path in (one, other)}
    if len(spelled) > 1 or not _same_file(one.parent, other.parent) or not _same_file(one, other):
        return False
    try:
        return one.name == other.name or not {one.name, other.name} <= set(os.listdir(one.parent))
    except OSError:
        return False


def _same_file(one: Path, other: Path) -> bool:
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def rescan(vault: Path, pattern: str) -> int:
    return len(find_by_source(vault, pattern))


def erase(vault: Path, nodes: list[MemoryNode], source: str | None = None) -> Receipt:
    """Delete *nodes* (file + index) and write a receipt. Re-scans for *source* afterwards."""
    return erase_ids(vault, {n.id for n in nodes}, source)


def erase_ids(vault: Path, ids: set[str], source: str | None = None) -> Receipt:
    """`erase` for callers that hold only ids: a linked note is never read, so it has no node.

    Raises ValueError, before anything is deleted, when no receipt or index entry could be written.
    """
    vault = vault.expanduser().resolve()
    refused = receipts_link_out(vault)
    if refused:
        raise ValueError(f"{refused} Nothing was deleted.")
    try:
        with Storage(default_db_path(vault)) as storage:
            storage.check_writable()
            linked = storage.linked_rows(vault)
    except sqlite3.Error as exc:
        raise ValueError(index_unusable(exc)) from exc
    _make_erasures(vault)
    receipt = Receipt(when=datetime.now(UTC).isoformat(timespec="seconds"), vault=str(vault), source=source)
    with Storage(default_db_path(vault)) as storage:
        # Asked before the delete: a link to a copy in the vault leads nowhere after it.
        gone = {ident for ident in linked.keys() & ids if leads_nowhere(linked[ident])}
        for n in iter_nodes(vault):
            if n.id not in ids:
                continue
            try:
                n.path.unlink(missing_ok=True)
            except OSError as exc:  # the rescan below counts it; the receipt must still be written
                logger.warning("could not delete %r: %s", str(n.path), type(exc).__name__)
                continue
            receipt.deleted.append({"id": n.id, "type": n.type.value, "source": n.source,
                                    "content_sha256": _content_sha(n), "path": str(n.path)})
        unread: list[Path] = []
        broken: list[Path] = []
        left = [m for m in iter_nodes(vault, unread, broken)
                if m.id in ids or (source and _matches(m.source, source))]
        # After the files: a watcher that still saw a file could put its row back.
        back: set[str] = set()
        try:
            for ident in ids:
                storage.delete_node(ident)
            receipt.scrub_problem = storage.finish_erasure()
            back = {ident for ident in ids if storage.get_node_row(ident)} - {m.id for m in left}
        except sqlite3.Error as exc:
            receipt.scrub_problem = why_not(exc)
        receipt.index_scrubbed = receipt.scrub_problem is None
    if source:
        receipt.linked_not_checked = sorted(linked.keys() - ids)
    receipt.linked_files_left = [
        {"id": ident, "path": str(path), "link": str(link_of(path)), "gone": ident in gone}
        for ident, path in linked.items() if ident in gone or (ident in ids and not leads_nowhere(path))
    ]
    receipt.count = len(receipt.deleted)
    broken_copies, maybe = _broken_copies(broken, ids, source)
    receipt.remaining = [
        *(str(m.path) for m in left),
        *(str(path) for path in broken_copies),
        *(f"index entry {ident}" for ident in sorted(back)),
    ]
    receipt.remaining_after_rescan = len(receipt.remaining)
    receipt.unread = [str(path) for path in unread + maybe]
    label = re.sub(r"[^\w.-]", "_", source or "id")[:40]  # Windows takes few other characters in a name
    receipt.path = _write_record(vault, receipt.when, label, asdict(receipt))
    return receipt


def _erasures(vault: Path) -> Path:
    return vault / ".all41n14lla" / "erasures"


def _make_erasures(vault: Path) -> None:
    """Make the folder for receipts. ValueError when none can be written there."""
    out = _erasures(vault)
    try:
        out.mkdir(parents=True, exist_ok=True)
        if not os.access(out, os.W_OK | os.X_OK):
            raise PermissionError(13, "Permission denied")
    except OSError as exc:
        raise ValueError(f"No receipt can be written to {out}: {exc.strerror}. Nothing was deleted.") from exc


def _write_record(vault: Path, when: str, label: str, record: dict) -> str:
    """Write *record* to a new file and return its path, which the record holds too."""
    refused = receipts_link_out(vault)
    if refused:
        raise ValueError(refused)
    out = _erasures(vault)
    out.mkdir(parents=True, exist_ok=True)
    base = f"{when.replace(':', '').replace('+00:00', 'Z')}-{label}"
    # A receipt is proof; never overwrite one. Two erasures in the same second (easy through
    # the MCP tool) get -2, -3, ... instead of the second silently replacing the first.
    for attempt in range(1, 10_000):
        path = out / (f"{base}.json" if attempt == 1 else f"{base}-{attempt}.json")
        try:
            with path.open("x", encoding="utf-8") as fh:
                fh.write(json.dumps({**record, "path": str(path)}, indent=2))
        except FileExistsError:
            continue
        return str(path)
    raise RuntimeError(f"could not find a free receipt name for {base} in {out}")


def open_receipts(vault: Path, storage: Storage) -> list[str]:
    """Names of the receipts that only wait for the index to be scrubbed.

    Not the ones with a copy left, a place that could not be read or a note that is back in the
    index: their text can still be there.
    """
    waiting: list[str] = []
    settled: set[str] = set()
    for path in sorted(_erasures(vault).glob("*.json")):
        try:
            record = json.loads(read_file(path))
            settled.update(record.get("settles", []))
            if record.get("index_scrubbed") is not False or record["remaining_after_rescan"] or record.get("unread"):
                continue
            gone = [entry["id"] for entry in record["deleted"] + record.get("linked_files_left", [])]
            if not any(storage.get_node_row(ident) for ident in gone):
                waiting.append(path.name)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            logger.debug("skipping %s: not a receipt (%s)", path, exc)
    return [name for name in waiting if name not in settled]


def settle(vault: Path, receipts: list[str]) -> str:
    """Record that the index is scrubbed now. The receipts themselves stay as they were written."""
    when = datetime.now(UTC).isoformat(timespec="seconds")
    record = {"when": when, "vault": str(vault), "settles": receipts, "index_scrubbed": True}
    return _write_record(vault, when, "reconcile", record)
