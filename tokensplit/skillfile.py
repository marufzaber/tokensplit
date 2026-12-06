# SPDX-License-Identifier: Apache-2.0
"""`tokensplit install-skill`: copy the /tokensplit skill into a Claude skills folder."""
import os

DEFAULT_DIR = os.path.join("~", ".claude", "skills")


class SkillError(Exception):
    """The skill could not be installed (message says why and what to do)."""


def skill_text():
    """SKILL.md from an installed package (tokensplit.skill), else from a source checkout."""
    try:
        from importlib.resources import files
        return files("tokensplit.skill").joinpath("SKILL.md").read_text(encoding="utf-8")
    except (ImportError, ModuleNotFoundError, FileNotFoundError, OSError, TypeError):
        pass
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(repo, "skills", "tokensplit", "SKILL.md")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        raise SkillError("SKILL.md is missing from this tokensplit install; reinstall tokensplit")


def install(skills_dir=None, force=False):
    """Write <skills_dir>/tokensplit/SKILL.md. Returns (path, what happened: installed / unchanged /
    replaced). An existing, different SKILL.md is only replaced with force."""
    target_dir = os.path.join(os.path.expanduser(skills_dir or DEFAULT_DIR), "tokensplit")
    path = os.path.join(target_dir, "SKILL.md")
    text = skill_text()
    old = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
        if old == text:
            return path, "unchanged"
        if not force:
            raise SkillError(f"{path} exists and differs from this version; use --force to replace it")
    os.makedirs(target_dir, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return path, "replaced" if old is not None else "installed"
