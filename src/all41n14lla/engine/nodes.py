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

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

import frontmatter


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


def _as_list(value: Any) -> list[str]:
    """Coerce a frontmatter list field to ``list[str]``, tolerant like _parse_dt."""
    return [str(item) for item in value] if isinstance(value, (list, tuple)) else []


def _as_float(value: Any) -> float:
    """Coerce a frontmatter float field to ``float``, tolerant like _parse_dt."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0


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
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_markdown(), encoding="utf-8")
        self.path = path
        return path

    @classmethod
    def from_file(cls, path: Path) -> MemoryNode:
        post = frontmatter.load(str(path))
        meta = post.metadata
        return cls(
            id=str(meta["id"]),
            type=NodeType(meta["type"]),
            tags=_as_list(meta.get("tags")),
            links=_as_list(meta.get("links")),
            created=_parse_dt(meta.get("created")),
            updated=_parse_dt(meta.get("updated")),
            stale=bool(meta.get("stale", False)),
            decay=_as_float(meta.get("decay", 0.0)),
            source=(str(meta["source"]) if meta.get("source") else None),
            source_hash=(str(meta["source_hash"]) if meta.get("source_hash") else None),
            answers=_as_list(meta.get("answers")),
            content=post.content,
            path=path,
        )
