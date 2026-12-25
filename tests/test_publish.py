import re
import subprocess
import tomllib
from pathlib import Path

import yaml

import all41n14lla


def test_the_package_says_its_own_version():
    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    assert all41n14lla.__version__ == version
    assert f"## {version} " in (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"> **Status:** `v{version}`" in (root / "README.md").read_text(encoding="utf-8")


def test_publish_gate():
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/publish.yml").read_text())
    assert workflow.get("on", workflow.get(True)) == {"push": {"tags": ["v*"]}}
    assert workflow["permissions"] == {"contents": "read"}
    build = workflow["jobs"]["build"]
    assert "permissions" not in build
    publish = workflow["jobs"]["publish"]
    assert publish["needs"] == "build"
    assert publish["environment"] == "pypi"
    assert publish["permissions"] == {"id-token": "write"}
    # The names are checked here. That each commit belongs to its action needs a look on GitHub.
    assert [s["uses"].split("@")[0] for s in build["steps"] + publish["steps"] if "uses" in s] == [
        "actions/checkout", "actions/setup-python", "actions/upload-artifact",
        "actions/download-artifact", "pypa/gh-action-pypi-publish",
    ]
    for step in build["steps"] + publish["steps"]:
        if "uses" in step:
            assert re.fullmatch(r".+@[0-9a-f]{40}", step["uses"])
    commands = [s["run"] for s in build["steps"] if "run" in s]
    gate = commands[0]
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    for tag, expected in [(f"v{version}", 0), ("v0.0.0-invalid", 1)]:
        result = subprocess.run(["bash", "-ec", 'GITHUB_REF_NAME="$1"\n' + gate, "gate", tag], cwd=root, check=False)
        assert result.returncode == expected
    assert commands.index("python -m pytest -q") < commands.index("python -m build")
