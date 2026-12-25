"""The four node types and the MemoryNode dataclass.

Each node lives as a markdown file with YAML frontmatter::

    ---
    id: <uuid>
    type: concept|pattern|episode|constraint
    tags: [...]
    links: [...]
    answers: [...]   # optional: questions this memory answers (the second view)
    created: <iso8601>
    updated: <iso8601>
    stale: false
    decay: 0.0
    ---
    <content body>
"""
from __future__ import annotations

import errno
import math
import os
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

import frontmatter
import yaml
from frontmatter.default_handlers import SafeLoader, YAMLHandler

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_FRONT_MATTER_BYTES = 64 * 1024
MAX_FRONT_MATTER_DEPTH = 20


def _open_without_waiting(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))


def read_file(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    """The one way to read a file of the vault. Never waits and never reads more than *limit*.

    ValueError for what is no regular file, such as a pipe: it holds no text. OSError for a file that
    may hold text and cannot be read, also because it is too large.
    """
    # Asked again after the open, because the file can be swapped for a pipe in between.
    if stat.S_ISREG(os.stat(path).st_mode):
        with open(path, "rb", opener=_open_without_waiting) as file:
            if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                data = file.read(limit + 1)
                if len(data) > limit:
                    size = f"{limit // 1024**2} MB" if limit >= 1024**2 else f"{limit} bytes"
                    raise OSError(errno.EFBIG, f"Larger than {size}", str(path))
                return data
    raise ValueError(f"{path} is not a regular file")


def read_text(path: Path, errors: str = "strict") -> str:
    return read_file(path).decode("utf-8", errors).replace("\r\n", "\n").replace("\r", "\n")


def _check_front_matter(text: str) -> None:
    """Refuse front matter that is small on disk and huge once it is read."""
    handler = frontmatter.detect_format(text, frontmatter.handlers)
    parts = handler.FM_BOUNDARY.split(text, 2) if handler and handler.FM_BOUNDARY else []
    if len(parts) < 3:
        return
    if len(parts[1].encode("utf-8")) > MAX_FRONT_MATTER_BYTES:
        raise ValueError(f"front matter is larger than {MAX_FRONT_MATTER_BYTES // 1024} KB")
    if not isinstance(handler, YAMLHandler):
        return
    depth = 0
    for event in yaml.parse(parts[1], Loader=SafeLoader):
        depth += isinstance(event, yaml.CollectionStartEvent) - isinstance(event, yaml.CollectionEndEvent)
        if depth > MAX_FRONT_MATTER_DEPTH or isinstance(event, yaml.AliasEvent):
            raise ValueError("front matter uses a YAML alias or is nested too deeply")


def front_matter(text: str) -> tuple[str, dict[str, str] | None]:
    """What stands in the front matter of a file that is no note, and its id and source as text.

    None in place of these two when it is broken, and an empty dict when there is no front matter.
    """
    text = text.lstrip("\ufeff").strip()
    handler = frontmatter.detect_format(text, frontmatter.handlers)
    if handler is None:
        return "", {}
    written = text  # all of it when no end is found
    try:
        written, _ = handler.split(text)
        _check_front_matter(text)
        fields = handler.load(written)
        return written, {"id": _as_text(fields.get("id", "")), "source": _as_text(fields.get("source") or "")}
    except Exception:  # noqa: BLE001 — any failure means that it is broken
        return written, None


class NodeType(str, Enum):
    CONCEPT = "concept"
    PATTERN = "pattern"
    EPISODE = "episode"
    CONSTRAINT = "constraint"


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    return _now()


def _as_text(value: Any) -> str:
    """*value* as text. ValueError for half a character, which JSON can spell and no index takes."""
    text = str(value)
    text.encode("utf-8")
    return text


def _as_list(value: Any) -> list[str]:
    """Coerce a frontmatter list field to ``list[str]``, tolerant like _parse_dt."""
    return [_as_text(item) for item in value] if isinstance(value, (list, tuple)) else []


def _as_float(value: Any) -> float:
    """Coerce a frontmatter float field to ``float``, tolerant like _parse_dt. The index takes no NaN."""
    try:
        number = 0.0 if isinstance(value, bool) else float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0


@dataclass
class MemoryNode:
    type: NodeType
    content: str
    id: str = field(default_factory=lambda: str(uuid4()))
    tags: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    created: datetime = field(default_factory=_now)
    updated: datetime = field(default_factory=_now)
    stale: bool = False
    decay: float = 0.0
    # Provenance (2026-09-03): where a devoured memory came from. None for memories the user
    # typed. Both travel in frontmatter so the answer to "where did this come from?" is in the
    # file itself, not in a side database.
    source: str | None = None
    source_hash: str | None = None
    # Second view (2026-12-02): questions this memory answers, in the asker's words rather than
    # the note's. Indexed for recall next to the content, so a differently worded question can
    # still find the memory. Optional; absent from frontmatter when empty.
    answers: list[str] = field(default_factory=list)
    path: Path | None = None

    def to_frontmatter(self) -> dict[str, Any]:
        fm: dict[str, Any] = {
            "id": self.id,
            "type": self.type.value,
            "tags": list(self.tags),
            "links": list(self.links),
            "created": self.created.isoformat(),
            "updated": self.updated.isoformat(),
            "stale": self.stale,
            "decay": self.decay,
        }
        if self.answers:
            fm["answers"] = list(self.answers)
        if self.source:
            fm["source"] = self.source
        if self.source_hash:
            fm["source_hash"] = self.source_hash
        return fm

    def to_markdown(self) -> str:
        post = frontmatter.Post(self.content, **self.to_frontmatter())
        return frontmatter.dumps(post)

    def write(self, path: Path) -> Path:
        text = self.to_markdown()
        try:
            self._from_text(text)
            if len(text.encode("utf-8")) > MAX_FILE_BYTES:
                raise ValueError(f"larger than {MAX_FILE_BYTES // 1024**2} MB")
        except Exception as exc:
            raise ValueError(f"Not saved, because the note could not be read back: {exc}") from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.path = path
        return path

    @classmethod
    def from_file(cls, path: Path) -> MemoryNode:
        """Read a note. OSError when the file cannot be read, ValueError when it is not a note."""
        try:
            node = cls._from_text(read_text(path))
        except OSError:
            raise
        except Exception as exc:
            raise ValueError(f"{path} is not a memory note ({type(exc).__name__})") from exc
        node.path = path
        return node

    @classmethod
    def _from_text(cls, text: str) -> MemoryNode:
        text = text.strip()
        _check_front_matter(text)
        post = frontmatter.loads(text)
        meta = post.metadata
        return cls(
            id=_as_text(meta["id"]),
            type=NodeType(meta["type"]),
            tags=_as_list(meta.get("tags")),
            links=_as_list(meta.get("links")),
            created=_parse_dt(meta.get("created")),
            updated=_parse_dt(meta.get("updated")),
            stale=bool(meta.get("stale", False)),
            decay=_as_float(meta.get("decay", 0.0)),
            source=(_as_text(meta["source"]) if meta.get("source") else None),
            source_hash=(_as_text(meta["source_hash"]) if meta.get("source_hash") else None),
            answers=_as_list(meta.get("answers")),
            content=post.content,
        )
