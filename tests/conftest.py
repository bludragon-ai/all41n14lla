"""Shared pytest fixtures for all41n14lla tests."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from all41n14lla.engine.storage import NODE_FOLDERS, Storage, default_db_path


def _make_vault(root: Path) -> Path:
    for folder in NODE_FOLDERS:
        (root / folder).mkdir(parents=True, exist_ok=True)
    with Storage(default_db_path(root)):
        pass
    return root


@pytest.fixture
def scratch_vault(tmp_path: Path, monkeypatch) -> Path:
    vault = _make_vault(tmp_path / "vault")
    monkeypatch.setenv("ALL41N14LLA_VAULT", str(vault))
    return vault


def in_time(work, seconds: float = 10):
    """Run *work* in a thread and return its answer. Fails, instead of hanging, when it takes too long."""
    answers: list = []

    def run() -> None:
        try:
            answers.append((work(), None))
        except BaseException as exc:  # noqa: BLE001 — the test gets it
            answers.append((None, exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert answers, f"still running after {seconds} seconds"
    answer, exc = answers[0]
    if exc:
        raise exc
    return answer
