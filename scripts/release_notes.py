# SPDX-License-Identifier: Apache-2.0
"""Print the CHANGELOG.md section for the version in pyproject.toml (the release notes).

    python3 -I scripts/release_notes.py                 # check only: version has a changelog section
    python3 -I scripts/release_notes.py --tag v0.1.0    # also: tag matches, section is dated

Exits 1 with a reason on stderr when the version, tag and changelog disagree. Used by the
release workflow (.github/workflows/release.yml); standard library only.
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def project_version(pyproject_text):
    m = re.search(r'^version = "([^"]+)"', pyproject_text, re.M)
    if not m:
        raise ValueError("pyproject.toml has no version = \"...\" line")
    return m.group(1)


def changelog_section(changelog_text, version):
    """(heading, body) of the '## <version> ...' section, or raise ValueError."""
    heads = list(re.finditer(r"^## +\[?([^\]\s]+)\]?(.*)$", changelog_text, re.M))
    for i, h in enumerate(heads):
        if h.group(1) == version:
            end = heads[i + 1].start() if i + 1 < len(heads) else len(changelog_text)
            body = changelog_text[h.end():end].strip()
            if not body:
                raise ValueError(f"CHANGELOG.md section {version} is empty")
            return h.group(0).strip(), body
    raise ValueError(f"CHANGELOG.md has no '## {version}' section")


def release_notes(pyproject_text, changelog_text, tag=None):
    version = project_version(pyproject_text)
    heading, body = changelog_section(changelog_text, version)
    if tag is not None:
        if tag != f"v{version}":
            raise ValueError(f"tag {tag} does not match pyproject.toml version {version} (expected v{version})")
        if "unreleased" in heading.lower():
            raise ValueError(f"CHANGELOG.md still says '{heading}': put the release date in the heading")
    return body + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", help="the git tag being released, e.g. v0.1.0")
    args = ap.parse_args(argv)
    try:
        notes = release_notes((ROOT / "pyproject.toml").read_text(encoding="utf-8"),
                              (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), args.tag)
    except (OSError, ValueError) as e:
        print(f"release_notes: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
