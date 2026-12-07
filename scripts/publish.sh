#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Upload a GitHub release's wheel and sdist to PyPI. The repository owner runs this; see
# docs/releasing.md. The token comes from PYPI_TOKEN and is passed to twine in its environment,
# never on a command line and never printed.
#
#   scripts/publish.sh v0.2.0              # upload to PyPI
#   scripts/publish.sh v0.2.0 --test       # upload to TestPyPI (PYPI_TOKEN must be a TestPyPI token)
#   scripts/publish.sh v0.2.0 --check      # download and twine check only; no token needed
#
# Needs python3 and either gh or curl. Uploads exactly the files attached to the GitHub release.
set -eu

REPO=marufzaber/tokensplit
die() { echo "publish: $*" >&2; exit 1; }

tag=${1:-}
mode=${2:-pypi}
case "$tag" in v[0-9]*) ;; *) die "usage: scripts/publish.sh vX.Y.Z [--test|--check]" ;; esac
case "$mode" in pypi|--test|--check) ;; *) die "unknown option $mode (use --test or --check)" ;; esac
version=${tag#v}
if [ "$mode" != --check ] && [ -z "${PYPI_TOKEN:-}" ]; then
  die "set PYPI_TOKEN first, without echoing it: read -rs PYPI_TOKEN && export PYPI_TOKEN"
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/tokensplit-publish.XXXXXX")
trap 'rm -rf "$work"' EXIT INT TERM
dist="$work/dist"
mkdir "$dist"

# 1. the release files, exactly as the release workflow built them
wheel="tokensplit_cli-$version-py3-none-any.whl"
sdist="tokensplit_cli-$version.tar.gz"
if command -v gh >/dev/null 2>&1; then
  gh release download "$tag" -R "$REPO" -D "$dist" -p "$wheel" -p "$sdist" || die "cannot download the $tag release files"
else
  for f in "$wheel" "$sdist"; do
    curl -fsSL -o "$dist/$f" "https://github.com/$REPO/releases/download/$tag/$f" || die "cannot download $f for $tag"
  done
fi
[ -s "$dist/$wheel" ] && [ -s "$dist/$sdist" ] || die "the $tag release must have $wheel and $sdist"
echo "publish: $tag release files:"; ls -l "$dist" | sed 1d

# 2. twine, in its own throwaway environment (TWINE overrides it, for tests)
if [ -z "${TWINE:-}" ]; then
  python3 -m venv "$work/venv" || die "python3 -m venv failed (on Debian/Ubuntu: apt install python3-venv)"
  "$work/venv/bin/python" -m pip install --quiet --disable-pip-version-check twine || die "cannot install twine"
  TWINE="$work/venv/bin/twine"
fi
"$TWINE" check --strict "$dist"/* || die "twine check failed; nothing uploaded"
[ "$mode" = --check ] && { echo "publish: $tag passes twine check (nothing uploaded)"; exit 0; }

# 3. upload; the token travels only in TWINE_PASSWORD
if [ "$mode" = --test ]; then
  url=https://test.pypi.org/legacy/; page=https://test.pypi.org/project/tokensplit-cli/$version/
else
  url=https://upload.pypi.org/legacy/; page=https://pypi.org/project/tokensplit-cli/$version/
fi
TWINE_USERNAME=__token__ TWINE_PASSWORD="$PYPI_TOKEN" TWINE_NON_INTERACTIVE=1 \
  "$TWINE" upload --repository-url "$url" --disable-progress-bar "$dist"/* || die "upload failed"
echo "publish: uploaded $tag -> $page"
if [ "$mode" = --test ]; then
  echo "publish: try it: pipx install --index-url https://test.pypi.org/simple/ tokensplit-cli==$version && tokensplit --version"
else
  echo "publish: try it: pipx install tokensplit-cli && tokensplit --version"
fi
