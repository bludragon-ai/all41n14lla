from pathlib import Path

import pytest
from typer.testing import CliRunner

from all41n14lla import server
from all41n14lla.cli import app
from all41n14lla.persona import Persona, persona_text, write_persona


def test_write_persona_renders_into_existing_vault(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()

    path = write_persona(vault, Persona("Aster", "Captain", "warm and direct"))

    assert path == vault / "PERSONA.md"
    text = path.read_text()
    assert "Persona: Aster" in text
    assert "Captain" in text
    assert "warm and direct" in text


def test_persona_text_returns_none_when_unset(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()

    assert persona_text(vault) is None


def test_persona_text_returns_written_content(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    write_persona(vault, Persona("Aster", "Captain", "direct"))

    text = persona_text(vault)

    assert text is not None
    assert "Aster" in text


@pytest.mark.parametrize("cli", [False, True])
@pytest.mark.parametrize("inside", [False, True])
def test_linked_persona(tmp_path: Path, monkeypatch, cli, inside) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    real = (vault if inside else tmp_path) / "voice.txt"
    real.write_text("PRIVATE")
    (vault / "PERSONA.md").symlink_to(real)
    if cli:
        result = CliRunner().invoke(app, ["persona", "--vault", str(vault)])
        assert result.exit_code == (0 if inside else 1)
        said = result.output
    else:
        monkeypatch.setenv("ALL41N14LLA_VAULT", str(vault))
        said = str(server.identity())
    assert ("PRIVATE" in said) is inside
    assert ("leaves the vault" in " ".join(said.split())) is not inside
