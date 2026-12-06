# Contributing to tokensplit

Thanks for helping. tokensplit is small on purpose: Python 3.10+, the standard library only at
runtime, and rules that give the same numbers from the same logs every time.

## Set up

```bash
git clone https://github.com/marufzaber/tokensplit
cd tokensplit
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[test]" pytest-cov
python3 -m pytest -q --cov          # all tests, with the 85% coverage gate CI uses
tokensplit demo --out demo.html     # a sample report from made-up agents
```

Without installing, `python3 -m tokensplit ...` works from the root of a clone.
How the tests and fixtures are laid out: [tests/TEST_PLAN.md](tests/TEST_PLAN.md).

## How a change gets in

1. **Issue first.** Open an issue (or comment on an existing one) before a pull request, so we can
   agree on the change before you write it. Bugs: use the bug form. Small typo fixes can skip this.
2. **One issue, one small pull request.** Name the branch `<issue number>-<short-slug>`. Fill in the
   template: `Closes #N`, what changed, how you tested it.
3. **Tests.** Every code change comes with tests, or says in the pull request why it has none. A new
   labeling rule gets a small synthetic fixture with exact expected labels and numbers.
4. **Review.** A maintainer reviews every pull request; CI must pass. We squash-merge.
5. **Bugs you notice along the way** go into a new issue, not into the same pull request.

Keep the runtime free of third-party packages. Every `.py` file starts with
`# SPDX-License-Identifier: Apache-2.0`. Report changes must not add conversation text: the report
holds numbers and names only, and `tests/test_privacy.py` lists every key a report may contain.

## Never share real data

tokensplit reads real agent logs, so this rule matters more than usual. In issues, pull requests,
commits, test fixtures and screenshots:

- **No real agent, room, project or person names**, and **no dollar figures** from your own reports.
  Replace them (`Agent A`, `Room 1`, `$X`) or describe the shape of the problem instead.
- **No transcripts, trace files or report files** (`report*.json`, `report*.html`), not even short
  excerpts. If a bug needs data to reproduce, write a small synthetic file that shows it, or describe
  the fields involved.
- **No tokens, keys or secrets.**

Test fixtures are synthetic only. If you post real data by mistake, edit it out and tell a
maintainer, who can delete the edit history.

## Releases

Maintainers release by tag: [docs/releasing.md](docs/releasing.md). User-facing changes go into
[CHANGELOG.md](CHANGELOG.md) in the same pull request.

## License

By contributing you agree that your contribution is licensed under the
[Apache License 2.0](LICENSE), as the rest of the project.
