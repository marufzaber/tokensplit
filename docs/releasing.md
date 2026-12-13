# Releasing tokensplit

The version is written in one place: `version` in `pyproject.toml`. `tokensplit --version` reads it
(from the package metadata once installed, from `pyproject.toml` in a clone).

## A GitHub release

1. In a pull request:
   - set `version` in `pyproject.toml` (for example `0.1.0`);
   - in `CHANGELOG.md`, give that version a section and put the date in its heading:
     `## 0.1.0 - 2026-12-15` (not `unreleased`);
   - in `README.md` and `skills/tokensplit/SKILL.md`, set the tag in the install lines
     (`git+https://github.com/marufzaber/tokensplit@v0.1.0`); a test fails until they match.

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

The workflow never uploads to PyPI. The package name is `tokensplit-cli`; it installs the
`tokensplit` command (`pipx install tokensplit-cli`). `scripts/publish.sh` uploads exactly the wheel
and sdist attached to the GitHub release, after `twine check`. It reads the token from `PYPI_TOKEN`
and passes it to twine only in the environment: never on a command line, never printed. It needs
`python3` (with `venv`; on Debian/Ubuntu `apt install python3-venv`) and `gh` or `curl`.

The three commands, from any folder (use a PyPI API token scoped to the project once it exists;
the first upload needs an account-wide token):

    git clone --depth 1 https://github.com/marufzaber/tokensplit && cd tokensplit
    read -rs PYPI_TOKEN && export PYPI_TOKEN     # paste the token, then Enter; it is not shown
    scripts/publish.sh v0.2.0

Then check it: `pipx install tokensplit-cli && tokensplit --version`.

Optional first: `scripts/publish.sh v0.2.0 --check` downloads the files and runs `twine check`
without a token. To rehearse on TestPyPI, put a TestPyPI token in `PYPI_TOKEN` and run
`scripts/publish.sh v0.2.0 --test`. PyPI never accepts the same version twice, so a mistake needs a
new version; TestPyPI is the place to find it.

On PyPI the project page is the README. The release workflow rewrites its relative links to
absolute GitHub links pinned to the tag (`scripts/pypi_readme.py`) before building, so the links
and the screenshot work there; the committed README keeps relative links.

## The README screenshot

`docs/images/demo.png` shows the report from `tokensplit demo` (synthetic data only, never a real
office). Re-take it when the report's first screen changes:

    tokensplit demo --out /tmp/demo.html
    google-chrome --headless --disable-gpu --hide-scrollbars --window-size=1000,760 \
      --screenshot=docs/images/demo.png file:///tmp/demo.html

Look at the image before committing: it should show only the demo's made-up agents.

## The walkthrough GIF

`docs/images/demo.gif` is a one-minute walkthrough of the same demo: install, `tokensplit demo`,
the report (headline, findings, agents and who causes whom), and `tokensplit summary`. It runs the
real commands on this checkout and needs `google-chrome` and `ffmpeg` (about 5 minutes):

    python3 -I scripts/demo_gif.py               # writes docs/images/demo.gif
    python3 -I scripts/demo_gif.py --keep /tmp/frames --out /tmp/demo.gif   # keep the frames to check

Re-record it when the report or the commands change, and check the frames the same way.

`docs/images/watch.gif` is 20 seconds of `tokensplit watch` on `tokensplit demo --live`, recorded
the same way with `python3 -I scripts/watch_clip.py` (about 2 minutes). Re-record it when the watch
frame changes.
