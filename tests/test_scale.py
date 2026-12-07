# SPDX-License-Identifier: Apache-2.0
"""Scale (#23): an opt-in smoke run with a time and memory budget.

The smoke run generates ~50k model calls per source with tests/scale/make_scale.py and reads them
with tests/scale/bench.py in a fresh process. It is slow, so it runs only with TOKENSPLIT_SCALE=1
(the CI job "scale-smoke"); the 1M-call numbers are in tests/scale/README.md.
"""
import json, os, subprocess, sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCALE = os.path.join(HERE, "scale")
BUDGET_S = float(os.environ.get("TOKENSPLIT_SCALE_BUDGET", "30"))  # per source, 50k calls


@pytest.mark.skipif(os.environ.get("TOKENSPLIT_SCALE") != "1", reason="slow: set TOKENSPLIT_SCALE=1")
@pytest.mark.parametrize("source", ["isomux", "otel", "openai"])
def test_smoke_50k_calls_within_budget(tmp_path_factory, source):
    out = tmp_path_factory.getbasetemp() / "scale50k"
    if not (out / "isomux").exists():
        subprocess.run([sys.executable, "-I", os.path.join(SCALE, "make_scale.py"), str(out),
                        "--agents", "200", "--calls", "50000"], check=True)
    p = subprocess.run([sys.executable, "-I", os.path.join(SCALE, "bench.py"), str(out), source],
                       check=True, capture_output=True, text=True)
    m = json.loads(p.stdout.strip().splitlines()[-1])
    print(m)
    assert m["calls"] >= 49_000
    assert m["seconds"] < BUDGET_S, m
    assert max(m["peak_rss_mb"], m["worker_peak_rss_mb"]) < 400, m
    assert m["html_mb"] < 1 and m["json_mb"] < 20, m
