# SPDX-License-Identifier: Apache-2.0
"""The committed fixture office must match what make_fixtures.py generates."""
import filecmp, os

import make_fixtures
from conftest import OFFICE


def test_committed_fixtures_match_generator(tmp_path):
    make_fixtures.build(str(tmp_path))
    gen = sorted(os.path.relpath(os.path.join(r, f), tmp_path) for r, _, fs in os.walk(tmp_path) for f in fs)
    com = sorted(os.path.relpath(os.path.join(r, f), OFFICE) for r, _, fs in os.walk(OFFICE) for f in fs)
    assert gen == com, "run: python3 -I tests/fixtures/make_fixtures.py"
    _, mismatch, errors = filecmp.cmpfiles(tmp_path, OFFICE, gen, shallow=False)
    assert mismatch == errors == [], "run: python3 -I tests/fixtures/make_fixtures.py"
