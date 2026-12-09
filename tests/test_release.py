# SPDX-License-Identifier: Apache-2.0
"""The release files agree: one version in pyproject.toml, a changelog section for it, notes script."""
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("release_notes", ROOT / "scripts" / "release_notes.py")
rn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rn)

PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

CHANGELOG = """# Changelog

## 0.2.0 - unreleased

- New thing.

## [0.1.0] - 2026-12-15

### Added
- First release.

## 0.0.9 - 2026-11-01
"""


def test_version_is_written_only_in_pyproject():
    import tokensplit
    assert tokensplit.__version__ == rn.project_version(PYPROJECT)
    assert "dynamic" not in PYPROJECT
    init = (ROOT / "tokensplit" / "__init__.py").read_text(encoding="utf-8")
    assert not re.search(r'__version__ = "\d', init)


def test_changelog_has_the_current_version():
    heading, body = rn.changelog_section((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"),
                                         rn.project_version(PYPROJECT))
    assert body


def test_section_stops_at_the_next_heading():
    heading, body = rn.changelog_section(CHANGELOG, "0.1.0")
    assert heading == "## [0.1.0] - 2026-12-15"
    assert body == "### Added\n- First release."


@pytest.mark.parametrize("version, says", [("0.0.9", "empty"), ("0.3.0", "no '## 0.3.0'"),
                                           ("0.1", "no '## 0.1'")])
def test_section_missing_or_empty(version, says):
    with pytest.raises(ValueError, match=says):
        rn.changelog_section(CHANGELOG, version)


def test_tag_must_match_and_section_must_be_dated():
    py = 'name = "tokensplit-cli"\nversion = "0.1.0"\n'
    assert rn.release_notes(py, CHANGELOG, "v0.1.0") == "### Added\n- First release.\n"
    assert rn.release_notes(py, CHANGELOG) == "### Added\n- First release.\n"
    with pytest.raises(ValueError, match="does not match"):
        rn.release_notes(py, CHANGELOG, "v0.1.1")
    with pytest.raises(ValueError, match="does not match"):
        rn.release_notes(py, CHANGELOG, "0.1.0")
    py2 = py.replace("0.1.0", "0.2.0")
    assert rn.release_notes(py2, CHANGELOG) == "- New thing.\n"   # a pull request may say unreleased
    with pytest.raises(ValueError, match="release date"):
        rn.release_notes(py2, CHANGELOG, "v0.2.0")
    with pytest.raises(ValueError, match="no version"):
        rn.release_notes('name = "x"\n', CHANGELOG)


def test_script_runs_on_this_repo():
    ok = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "release_notes.py")],
                        capture_output=True, text=True)
    assert ok.returncode == 0 and ok.stdout.strip()
    bad = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "release_notes.py"), "--tag", "v9.9.9"],
                         capture_output=True, text=True)
    assert bad.returncode == 1 and "does not match" in bad.stderr and not bad.stdout


def test_version_without_pyproject_or_install(tmp_path, monkeypatch):
    """A copied package folder with no pyproject.toml beside it falls back to the installed metadata."""
    import tokensplit
    import importlib.metadata as md
    fake = tmp_path / "tokensplit" / "__init__.py"
    fake.parent.mkdir()
    fake.write_text("")
    monkeypatch.setattr(tokensplit, "__file__", str(fake))

    def missing(name):
        raise md.PackageNotFoundError(name)
    monkeypatch.setattr(md, "version", missing)
    assert tokensplit._version() == "0+unknown"
    monkeypatch.setattr(md, "version", lambda name: "1.2.3" if name == "tokensplit-cli" else None)
    assert tokensplit._version() == "1.2.3"


def test_install_lines_name_the_current_release():
    """README and the skill install from PyPI; a GitHub install line names the current release (#70, #59)."""
    version = rn.project_version(PYPROJECT)
    for rel in ("README.md", "skills/tokensplit/SKILL.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "pipx install tokensplit-cli" in text, rel
        found = re.findall(r"git\+https://github\.com/marufzaber/tokensplit(@[^\s\"`]*)?", text)
        assert all(ref == f"@v{version}" for ref in found), (rel, found)
        if rel == "README.md":  # the install-from-GitHub alternative stays, pinned to this release
            assert f"@v{version}" in found, rel
    assert "pipx upgrade tokensplit-cli" in (ROOT / "README.md").read_text(encoding="utf-8")
