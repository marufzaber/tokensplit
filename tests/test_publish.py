# SPDX-License-Identifier: Apache-2.0
"""Release-to-PyPI helpers (#59): README links for PyPI, and scripts/publish.sh with fake gh/curl/twine."""
import importlib.util
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("pypi_readme", ROOT / "scripts" / "pypi_readme.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)

BLOB = "https://github.com/marufzaber/tokensplit/blob/v9.9.9/"
RAW = "https://raw.githubusercontent.com/marufzaber/tokensplit/v9.9.9/"


# --- README links ------------------------------------------------------------------------------------

@pytest.mark.parametrize("src, want", [
    ("[method](docs/method.md)", f"[method]({BLOB}docs/method.md)"),
    ("[m](./docs/method.md#buckets)", f"[m]({BLOB}docs/method.md#buckets)"),
    ("![shot](docs/images/demo.png)", f"![shot]({RAW}docs/images/demo.png)"),
    ('![shot](docs/a.png "A title")', f'![shot]({RAW}docs/a.png "A title")'),
    ("[`docs/`](docs/)", f"[`docs/`]({BLOB}docs/)"),
    ('<img src="docs/a.png" width="600">', f'<img src="{RAW}docs/a.png" width="600">'),
    ('<a href="LICENSE">', f'<a href="{BLOB}LICENSE">'),
    ("[web](https://example.com/x)", "[web](https://example.com/x)"),
    ("[up](#quick-start)", "[up](#quick-start)"),
    ("[mail](mailto:x@example.com)", "[mail](mailto:x@example.com)"),
    ('<img src="https://example.com/a.png">', '<img src="https://example.com/a.png">'),
    ("no links (here)", "no links (here)"),
])
def test_rewrite(src, want):
    assert pr.rewrite(src, "v9.9.9") == want


def test_the_real_readme_has_no_relative_links_left(tmp_path):
    copy = tmp_path / "README.md"
    shutil.copy(ROOT / "README.md", copy)
    assert pr.main(["--ref", "v9.9.9", str(copy)]) == 0
    text = copy.read_text(encoding="utf-8")
    assert text != (ROOT / "README.md").read_text(encoding="utf-8")
    assert not [t for _, _, t, _ in pr.MD_LINK.findall(text) if pr._is_relative(t)]


def test_main_reports_links_it_cannot_fix(tmp_path, monkeypatch):
    f = tmp_path / "R.md"
    f.write_text("[a](b.md)\n")
    monkeypatch.setattr(pr, "rewrite", lambda text, ref: text)
    assert pr.main(["--ref", "v1", str(f)]) == 1


# --- publish.sh ----------------------------------------------------------------------------------------

TOKEN = "pypi-FAKE-TOKEN-do-not-print-0123456789"


def _exe(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def fakes(tmp_path):
    """A bin folder with fake gh, curl and twine; twine logs its arguments and password to calls.log."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls.log"
    make_files = 'for f in tokensplit_cli-$V-py3-none-any.whl tokensplit_cli-$V.tar.gz; do ' \
                 '[ "$f" = "${FAKE_MISSING:-}" ] || echo data > "$D/$f"; done\n'
    _exe(bin_ / "gh", 'echo "gh $*" >> "$LOG"\nV=${3#v}\nwhile [ $# -gt 0 ]; do [ "$1" = -D ] && D=$2; shift; done\n'
                      + make_files)
    _exe(bin_ / "curl", 'echo "curl $*" >> "$LOG"\nout=$3; f=${out##*/}\n'
                        '[ "$f" = "${FAKE_MISSING:-}" ] && exit 22\necho data > "$out"\n')
    _exe(bin_ / "twine", 'echo "twine $* PW=${TWINE_PASSWORD:-} USER=${TWINE_USERNAME:-}" >> "$LOG"\n'
                         '[ "$1" = check ] && [ -n "${FAKE_CHECK_FAILS:-}" ] && exit 1\nexit 0\n')
    return bin_, log


def run_publish(fakes, *args, token=TOKEN, gh=True, **env):
    bin_, log = fakes
    path_dir = bin_
    if not gh:  # a PATH with the tools the script needs, curl, and no gh
        path_dir = bin_.parent / "nogh"
        path_dir.mkdir(exist_ok=True)
        for tool in ("sh", "mktemp", "mkdir", "rm", "ls", "sed"):
            real = shutil.which(tool)
            if not (path_dir / tool).exists():
                (path_dir / tool).symlink_to(real)
        for tool in ("curl", "twine"):
            if not (path_dir / tool).exists():
                (path_dir / tool).symlink_to(bin_ / tool)
        path = str(path_dir)
    else:
        path = f"{bin_}{os.pathsep}{os.environ['PATH']}"
    e = {"PATH": path, "LOG": str(log), "TWINE": str(bin_ / "twine"), "TMPDIR": str(bin_.parent)}
    if token is not None:
        e["PYPI_TOKEN"] = token
    e.update(env)
    p = subprocess.run(["sh", str(ROOT / "scripts" / "publish.sh"), *args], env=e, capture_output=True, text=True)
    calls = log.read_text() if log.exists() else ""
    return p.returncode, p.stdout + p.stderr, calls


def test_upload_to_pypi_passes_the_token_only_in_the_environment(fakes):
    code, out, calls = run_publish(fakes, "v0.2.0")
    assert code == 0, out
    assert "gh release download v0.2.0 -R marufzaber/tokensplit" in calls
    assert "twine check --strict" in calls
    upload = [line for line in calls.splitlines() if line.startswith("twine upload")]
    assert len(upload) == 1 and "--repository-url https://upload.pypi.org/legacy/" in upload[0]
    assert upload[0].endswith(f"PW={TOKEN} USER=__token__")              # in the environment...
    assert TOKEN not in upload[0].split(" PW=")[0]                         # ...never in the arguments
    assert "tokensplit_cli-0.2.0-py3-none-any.whl" in upload[0] and "tokensplit_cli-0.2.0.tar.gz" in upload[0]
    assert TOKEN not in out
    assert "https://pypi.org/project/tokensplit-cli/0.2.0/" in out and "pipx install tokensplit-cli" in out
    assert not list(fakes[0].parent.glob("tokensplit-publish.*"))         # work folder removed


def test_upload_to_testpypi(fakes):
    code, out, calls = run_publish(fakes, "v0.2.0", "--test")
    assert code == 0, out
    assert "--repository-url https://test.pypi.org/legacy/" in calls and "test.pypi.org/simple/" in out


def test_check_needs_no_token_and_uploads_nothing(fakes):
    code, out, calls = run_publish(fakes, "v0.2.0", "--check", token=None)
    assert code == 0, out
    assert "twine check" in calls and "twine upload" not in calls and "nothing uploaded" in out


def test_curl_when_there_is_no_gh(fakes):
    code, out, calls = run_publish(fakes, "v0.2.0", "--check", gh=False)
    assert code == 0, out
    assert "gh release" not in calls
    assert "https://github.com/marufzaber/tokensplit/releases/download/v0.2.0/tokensplit_cli-0.2.0.tar.gz" in calls


@pytest.mark.parametrize("args, env, says", [
    ((), {}, "usage"),
    (("0.2.0",), {}, "usage"),
    (("v0.2.0", "--force"), {}, "unknown option"),
    (("v0.2.0",), {"PYPI_TOKEN": ""}, "read -rs PYPI_TOKEN"),
    (("v0.2.0",), {"FAKE_MISSING": "tokensplit_cli-0.2.0.tar.gz"}, "must have"),
    (("v0.2.0",), {"FAKE_CHECK_FAILS": "1"}, "nothing uploaded"),
])
def test_refuses(fakes, args, env, says):
    code, out, calls = run_publish(fakes, *args, **env)
    assert code == 1 and says in out, out
    assert "twine upload" not in calls


def test_missing_file_with_curl(fakes):
    code, out, calls = run_publish(fakes, "v0.2.0", gh=False, FAKE_MISSING="tokensplit_cli-0.2.0.tar.gz")
    assert code == 1 and "cannot download tokensplit_cli-0.2.0.tar.gz" in out


def test_script_is_executable():
    assert os.access(ROOT / "scripts" / "publish.sh", os.X_OK)
