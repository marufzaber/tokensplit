# SPDX-License-Identifier: Apache-2.0
"""Reading files in worker processes gives the same report as reading them one by one (#23)."""
import json

import pytest

from conftest import TS as ts
from tokensplit import otel, parallel, sources
from test_claude_code import claude_dir, team_dir  # noqa: F401  (pytest fixtures)


def same(a, b, path="$"):
    """Deep equality; floats to 1e-9 relative (merge order changes how floats add up)."""
    if isinstance(a, float) or isinstance(b, float):
        assert a == pytest.approx(b, rel=1e-9, abs=1e-12), path
    elif isinstance(a, dict):
        assert set(a) == set(b), path
        for k in a:
            same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]")
    else:
        assert a == b, path


@pytest.fixture
def always_parallel(monkeypatch):
    """Worker processes even for a few files; yields the number of pools started."""
    monkeypatch.setattr(parallel, "MIN_FILES", 1)
    monkeypatch.setattr(parallel, "MIN_TRACE_FILES", 1)
    pools = []
    real = parallel.ProcessPoolExecutor
    monkeypatch.setattr(parallel, "ProcessPoolExecutor", lambda **kw: pools.append(kw) or real(**kw))
    yield pools


def drop_time(r):
    r.pop("generated")
    return r


def test_isomux_office_same_with_workers(tmp_path, monkeypatch, always_parallel):
    cfg = tmp_path / "tokensplit.json"
    cfg.write_text(json.dumps({"routes": {"/api/tasks": "work"}, "tools": {"SendMessage": "work"},
                               "agents": {"Worker C": "waste"}}))
    args = ["--config", str(cfg)]
    one = ts.run_profile(monkeypatch, tmp_path / "a.json", args=[*args, "--jobs", "1"])
    assert not always_parallel
    two = ts.run_profile(monkeypatch, tmp_path / "b.json", args=[*args, "--jobs", "2"])
    assert [p["max_workers"] for p in always_parallel] == [2]
    assert one["overrides"]["rules"] and any(r["hits"] for r in one["overrides"]["rules"])
    same(drop_time(one), drop_time(two))


def test_prices_reach_the_workers(tmp_path, monkeypatch, always_parallel):
    free = {m: {k: 0 for k in ts.pricing.RATE_KEYS} for m in ts.pricing.load_prices()["models"]}
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"models": free}))
    r = ts.run_profile(monkeypatch, tmp_path / "r.json", args=["--prices", str(f), "--jobs", "2"])
    assert sum(r["groups"]["office"]["cost"].values()) == 0
    assert sum(r["groups"]["office"]["tokens"].values()) > 0


def test_claude_code_same_with_workers(claude_dir, always_parallel):  # noqa: F811
    from tokensplit import claude_code
    from test_claude_code import NOW
    one = claude_code.build_report(claude_dir=claude_dir, days=14, now=NOW, jobs=1)
    two = claude_code.build_report(claude_dir=claude_dir, days=14, now=NOW, jobs=2)
    assert len(always_parallel) == 1
    same(json.loads(json.dumps(one, default=list)), json.loads(json.dumps(two, default=list)))


def test_claude_code_teams_same_with_workers(team_dir, always_parallel):  # noqa: F811
    from tokensplit import claude_code
    from test_claude_code import NOW
    one = claude_code.build_report(claude_dir=team_dir, days=14, now=NOW, jobs=1)
    two = claude_code.build_report(claude_dir=team_dir, days=14, now=NOW, jobs=2)
    assert len(always_parallel) == 1 and one["pairs"]  # teammate turns name their sender
    same(json.loads(json.dumps(one, default=list)), json.loads(json.dumps(two, default=list)))


def _trace_files(tmp_path):
    from test_otel import agent_tool_trace, doc, office_trace
    paths = []
    for i, t in enumerate([office_trace(), agent_tool_trace()]):
        p = tmp_path / f"t{i}.json"
        p.write_text(json.dumps(doc(t)))
        paths.append(str(p))
    return paths


def test_otel_same_with_workers(tmp_path, always_parallel):
    paths = _trace_files(tmp_path)
    from test_otel import T0
    from datetime import datetime, timezone
    now = datetime.fromtimestamp(T0 / 1e9 + 3600, timezone.utc)
    one = otel.build_report_otel(paths, jobs=1, now=now)
    two = otel.build_report_otel(paths, jobs=2, now=now)
    assert len(always_parallel) == 1
    same(json.loads(json.dumps(one, default=list)), json.loads(json.dumps(two, default=list)))


def _split_like_a_rotating_exporter(src_dir, out_dir, kind):
    """Every trace's spans dealt in turn over three files, as a rotating file exporter cuts them."""
    import os
    out = [open(out_dir / f"part-{i}.jsonl", "w") for i in range(3)]
    n = 0
    for name in sorted(os.listdir(src_dir)):
        for line in open(os.path.join(src_dir, name)):
            if kind == "openai":  # one item per line: a trace record or a span
                out[n % 3].write(line)
                n += 1
                continue
            for rs in json.loads(line)["resourceSpans"]:
                for ss in rs["scopeSpans"]:
                    for sp in ss["spans"]:
                        part = dict(rs, scopeSpans=[dict(ss, spans=[sp])])
                        out[n % 3].write(json.dumps({"resourceSpans": [part]}) + "\n")
                        n += 1
    for f in out:
        f.close()
    return [str(out_dir / f"part-{i}.jsonl") for i in range(3)]


@pytest.mark.parametrize("kind", ["otel", "openai"])
@pytest.mark.parametrize("n_jobs", [1, 2])
def test_traces_split_over_files_same_as_whole(tmp_path, always_parallel, kind, n_jobs):
    """Traces cut over several files (hand-offs, tools, agent spans and, for the SDK, the trace record
    in other files than their calls) give the same report as the files read at once (#49 QA)."""
    import os, subprocess, sys
    from tokensplit import openai_agents
    src = tmp_path / "gen"
    subprocess.run([sys.executable, "-I", os.path.join(os.path.dirname(__file__), "scale", "make_scale.py"),
                    str(src), "--agents", "6", "--calls", "600", "--source", kind, "--now", "1796000000000"],
                   check=True, capture_output=True)
    (tmp_path / "split").mkdir()
    parts = _split_like_a_rotating_exporter(src / kind, tmp_path / "split", kind)
    loader = otel.load_spans if kind == "otel" else openai_agents.load_spans
    kw = {"source": "otel" if kind == "otel" else "openai_agents"}
    # reference: everything in one file, read at once (what main does for any number of files)
    one_file = tmp_path / "one.jsonl"
    one_file.write_text("".join(open(p).read() for p in parts))
    whole = otel.build_report_otel([str(one_file)], loader=loader, jobs=1, **kw)
    split = otel.build_report_otel(parts, loader=loader, jobs=n_jobs, **kw)
    w, sp = (json.loads(json.dumps(r, default=list)) for r in (whole, split))
    assert len([k for k in w["groups"] if k.startswith("agent:")]) == 6
    assert not any("Unmapped" in k or "no invoke_agent" in k for k in w["groups"])
    w.pop("generated"), sp.pop("generated")
    same(w, sp)


def test_read_entries_skips_other_line_types_unparsed(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text('{"type":"api-request","x":' + "[" * 5 + "\n"           # broken: never parsed
                 + json.dumps({"type": "user", "message": {"content": "hi"}}, separators=(",", ":")) + "\n"
                 + json.dumps({"parentUuid": None, "type": "assistant", "message": {}}) + "\n")
    got = sources.read_entries(str(f), frozenset(("user", "assistant")))
    assert [e["type"] for e in got] == ["user", "assistant"]
    assert len(sources.read_entries(str(f))) == 2  # without types: the broken line is skipped as before


def test_workers_start_from_forkserver_then_fork_then_spawn(monkeypatch):
    # fork() while another thread runs (record's receiver, a test's server) can deadlock a worker
    import multiprocessing
    from tokensplit import parallel
    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("fork is not available here (Windows)")
    for methods, want in ((["fork", "spawn", "forkserver"], "forkserver"), (["fork", "spawn"], "fork"),
                          (["spawn"], "spawn")):
        monkeypatch.setattr(multiprocessing, "get_all_start_methods", lambda m=methods: m)
        assert parallel._context().get_start_method() == want
