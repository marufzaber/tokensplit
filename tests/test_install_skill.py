# SPDX-License-Identifier: Apache-2.0
"""`tokensplit install-skill` copies skills/tokensplit/SKILL.md and never overwrites silently."""
import os

import pytest

from tokensplit import cli, skillfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(REPO, "skills", "tokensplit", "SKILL.md")


def run(capsys, *args):
    cli.main(["install-skill", *args])
    return capsys.readouterr().out


def test_installs_into_dir(tmp_path, capsys):
    out = run(capsys, "--dir", str(tmp_path))
    dst = tmp_path / "tokensplit" / "SKILL.md"
    assert out.startswith("installed ") and str(dst) in out
    assert dst.read_text() == open(SOURCE).read()


def test_same_content_is_a_no_op(tmp_path, capsys):
    run(capsys, "--dir", str(tmp_path))
    assert run(capsys, "--dir", str(tmp_path)).startswith("already up to date: ")


def test_refuses_to_overwrite_a_different_file_without_force(tmp_path, capsys):
    dst = tmp_path / "tokensplit" / "SKILL.md"
    dst.parent.mkdir()
    dst.write_text("my own edits")
    with pytest.raises(SystemExit) as e:
        run(capsys, "--dir", str(tmp_path))
    assert e.value.code == 2
    assert "--force" in capsys.readouterr().err
    assert dst.read_text() == "my own edits"
    assert run(capsys, "--dir", str(tmp_path), "--force").startswith("replaced ")
    assert dst.read_text() == open(SOURCE).read()
    assert not (tmp_path / "tokensplit" / "SKILL.md.tmp").exists()


def test_default_dir_is_claude_skills_under_home(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    run(capsys)
    assert (tmp_path / ".claude" / "skills" / "tokensplit" / "SKILL.md").exists()


def test_missing_skill_file_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setattr(skillfile, "__file__", str(tmp_path / "pkg" / "skillfile.py"))  # no checkout around it
    import importlib.resources as ir
    monkeypatch.setattr(ir, "files", lambda name: (_ for _ in ()).throw(ModuleNotFoundError(name)))
    with pytest.raises(skillfile.SkillError, match="reinstall"):
        skillfile.skill_text()


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0
    from tokensplit import __version__
    assert capsys.readouterr().out.strip() == f"tokensplit {__version__}"
