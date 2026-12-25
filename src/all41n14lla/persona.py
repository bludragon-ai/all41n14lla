"""Optional persona layer on top of a vault.

A vault works fine with no persona at all — this is an add-on, not a
requirement. `all41n14lla init --name/--address/--tone` writes PERSONA.md
into the vault; without those flags, `init` behaves exactly as before.
"""
from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from all41n14lla.engine.nodes import read_text
from all41n14lla.engine.storage import below_vault


@dataclass(frozen=True)
class Persona:
    name: str
    address: str
    tone: str


def render_persona(persona: Persona) -> str:
    template = files("all41n14lla.templates").joinpath("PERSONA.md").read_text(encoding="utf-8")
    return template.format(name=persona.name, address=persona.address, tone=persona.tone)


def write_persona(vault: Path, persona: Persona) -> Path:
    """Write PERSONA.md into an existing vault. Caller ensures the vault exists."""
    path = vault / "PERSONA.md"
    path.write_text(render_persona(persona), encoding="utf-8")
    return path


def _read_persona(vault: Path) -> tuple[str | None, str | None]:
    """The text of PERSONA.md, or why it is not read although it is there. Both None without one."""
    path = vault / "PERSONA.md"
    if not path.is_file():
        return None, None
    if below_vault(vault, path.resolve()) is None:
        return None, "PERSONA.md is a link that leaves the vault, so it was not read. Put the real file in the vault."
    try:
        return read_text(path), None
    except (OSError, ValueError) as exc:
        return None, f"PERSONA.md cannot be read ({type(exc).__name__})."


def persona_refused(vault: Path) -> str | None:
    """Why PERSONA.md is not read although it is there, or None.

    Its text goes to the agent as instructions. A link out of the vault could hand it any file.
    """
    return _read_persona(vault)[1]


def persona_text(vault: Path) -> str | None:
    """Return the vault's persona text, or None if no persona has been set or it was refused."""
    return _read_persona(vault)[0]
