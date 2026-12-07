# Releasing tokensplit

The version is written in one place: `version` in `pyproject.toml`. `tokensplit --version` reads it
(from the package metadata once installed, from `pyproject.toml` in a clone).

## A GitHub release

1. In a pull request:
   - set `version` in `pyproject.toml` (for example `0.1.0`);
   - in `CHANGELOG.md`, give that version a section and put the date in its heading:
     `## 0.1.0 - 2026-12-15` (not `unreleased`).

   Check it locally: `python3 -I scripts/release_notes.py --tag v0.1.0` prints the release notes, or
   says what does not match.
2. Merge it (QA review and green tests, as for any change).
3. Tag the merge commit on `main` and push the tag:

       git fetch origin && git tag v0.1.0 origin/main && git push origin v0.1.0

The `release` workflow then runs the tests, checks that the tag matches the version and that the
changelog section is dated, builds the sdist and the wheel, checks that the wheel installs and reports
the right version, and creates the GitHub release with both files and the changelog section as notes.
A tag with `a`, `b` or `rc` in it (`v0.2.0rc1`) becomes a pre-release.

If the workflow fails, nothing is published. Fix the cause in a pull request, then move the tag:
`git push origin :refs/tags/v0.1.0`, tag the new commit, and push the tag again.

## PyPI (manual; the repository owner only)

The workflow never uploads to PyPI. The package name is `tokensplit-cli` (the command stays
`tokensplit`). To publish a release that is already on GitHub:

    gh release download v0.1.0 -R marufzaber/tokensplit -D dist
    python3 -m pip install --upgrade twine
    python3 -m twine check dist/*
    python3 -m twine upload dist/*        # user: __token__, password: a PyPI API token

Uploading the same files that are on the GitHub release keeps the two identical. PyPI never accepts
the same version twice, so a mistake needs a new version. To try it first, upload to TestPyPI with
`--repository testpypi` and a TestPyPI token.

## The README screenshot

`docs/images/demo.png` shows the report from `tokensplit demo` (synthetic data only, never a real
office). Re-take it when the report's first screen changes:

    tokensplit demo --out /tmp/demo.html
    google-chrome --headless --disable-gpu --hide-scrollbars --window-size=1000,760 \
      --screenshot=docs/images/demo.png file:///tmp/demo.html

Look at the image before committing: it should show only the demo's made-up agents.
