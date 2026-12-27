import argparse

import pytest
from packaging.version import Version

from robotpy_installer import pyproject
from robotpy_installer.cli_init import Init
from robotpy_installer.installer import _WPILIB_YEAR as YEAR


def test_init_adds_robotpy_to_existing_project(tmp_path):
    path = tmp_path / "pyproject.toml"
    original = b"# keep this comment\r\n[tool.black]\r\nline-length = 100"
    path.write_bytes(original)
    init = Init(argparse.ArgumentParser())
    version = Version(f"{YEAR}.1.0")

    init.run(tmp_path / "robot.py", tmp_path, version)
    updated = path.read_bytes()
    assert updated.startswith(original)
    assert pyproject.load(tmp_path).robotpy_version == version

    init.run(tmp_path / "robot.py", tmp_path, Version(f"{YEAR}.2.0"))
    assert path.read_bytes() == updated


@pytest.mark.parametrize("content", ["[tool.black", "tool = { black = {} }"])
def test_init_leaves_incompatible_toml_untouched(tmp_path, content, capsys):
    path = tmp_path / "pyproject.toml"
    path.write_text(content, encoding="utf-8")
    init = Init(argparse.ArgumentParser())

    assert init.run(tmp_path / "robot.py", tmp_path, Version(f"{YEAR}.1.0")) is False
    assert "pyproject.toml" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == content
