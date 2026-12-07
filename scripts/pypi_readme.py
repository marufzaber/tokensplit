# SPDX-License-Identifier: Apache-2.0
"""Rewrite README.md's relative links for PyPI, which shows the README without the repository.

    python3 -I scripts/pypi_readme.py --ref v0.2.0 README.md     # rewrites the file in place

Links become https://github.com/marufzaber/tokensplit/blob/<ref>/<path> and images
https://raw.githubusercontent.com/marufzaber/tokensplit/<ref>/<path>, pinned to the release tag so
the PyPI page keeps matching the version it describes. Absolute URLs, #anchors and mailto: links are
left alone. The release workflow runs this on its checkout before building; the committed README
keeps relative links. Standard library only.
"""
import argparse
import re
import sys

REPO = "marufzaber/tokensplit"
# [text](target) or ![alt](target), and src="target" in inline HTML
MD_LINK = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)(\s+\"[^\"]*\")?\)")
HTML_SRC = re.compile(r'(\b(?:src|href)=")([^"]+)(")')


def _is_relative(target):
    return not re.match(r"^(?:[a-z][a-z0-9+.-]*:|#|//)", target, re.I)


def _absolute(target, ref, image):
    path = target[2:] if target.startswith("./") else target.lstrip("/")
    if image:
        return f"https://raw.githubusercontent.com/{REPO}/{ref}/{path}"
    return f"https://github.com/{REPO}/blob/{ref}/{path}"


def rewrite(text, ref):
    def md(m):
        bang, label, target, title = m.group(1), m.group(2), m.group(3), m.group(4) or ""
        if not _is_relative(target):
            return m.group(0)
        return f"{bang}[{label}]({_absolute(target, ref, bool(bang))}{title})"

    def html(m):
        attr, target, end = m.groups()
        if not _is_relative(target):
            return m.group(0)
        return attr + _absolute(target, ref, attr.lstrip().startswith("src")) + end

    return HTML_SRC.sub(html, MD_LINK.sub(md, text))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ref", required=True, help="git tag or commit the links point at, e.g. v0.2.0")
    ap.add_argument("path", help="the README to rewrite in place")
    a = ap.parse_args(argv)
    with open(a.path, encoding="utf-8") as fh:
        text = fh.read()
    new = rewrite(text, a.ref)
    with open(a.path, "w", encoding="utf-8") as fh:
        fh.write(new)
    left = [t for _, _, t, _ in MD_LINK.findall(new) if _is_relative(t)]
    print(f"pypi_readme: links point at {a.ref}" + (f"; still relative: {left}" if left else ""), file=sys.stderr)
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
