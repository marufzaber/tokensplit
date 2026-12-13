# SPDX-License-Identifier: Apache-2.0
"""tokensplit watch on trace sources (#96): OpenTelemetry and OpenAI Agents SDK files read as they
grow, agent runs in progress, the oracle against `report`, record --watch. Synthetic data only."""
import io, json, os, random, sys, textwrap
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone

import pytest

from tokensplit import cli, live, openai_agents, otel

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_otel import T0, Trace, doc  # noqa: E402
import test_openai_agents as oai  # noqa: E402

T0_MS = T0 // 1_000_000
MIN = 60_000
CANARY = "CANARY-watch-96"


def at(sec):
    """ms, sec seconds after T0 (2025-12-01T10:00:00Z)."""
    return T0_MS + int(sec * 1000)


def dt(sec):
    return datetime.fromtimestamp(at(sec) / 1000, timezone.utc)


def spans_by_end(*traces):
    """The spans of the traces in the order an SDK exports them: each when it ends."""
    return sorted((s for t in traces for s in t.spans), key=lambda s: int(s["endTimeUnixNano"]))


def doc_of(spans, service="svc"):
    return {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
                               "scopeSpans": [{"spans": spans}]}]}


def write_lines(path, docs, mode="w"):
    with open(path, mode) as fh:
        for d in docs:
            fh.write(json.dumps(d) + "\n")


def office_traces(n=6, seed=7):
    """n traces spread over two hours: agents with work and hand-off tools, some nested agents."""
    rnd, out = random.Random(seed), []
    for i in range(n):
        t = Trace(f"{i:032x}")
        base = i * 1500
        run = t.span("invoke_workflow Support", base, base + 1400, gen_ai__operation__name="invoke_workflow")
        a = t.agent(f"agent-{i % 3}", base + 1, base + 900, run)
        for k in range(rnd.randint(2, 5)):
            t.chat(base + 10 + 100 * k, a, inp=rnd.randint(500, 5000), out=rnd.randint(50, 500))
            if rnd.random() < 0.5:
                t.tool("search", base + 20 + 100 * k, a)
            else:
                t.tool("transfer_to_helper", base + 20 + 100 * k, a, gen_ai__transfer__mode="pass_control",
                       gen_ai__transfer__target__name="helper")
        h = t.agent("helper", base + 901, base + 1390, run)
        t.chat(base + 950, h, inp=3000, out=300)
        out.append(t)
    return out


def frame(w, now_sec):
    return w.tick(at(now_sec))


def rows(fr):
    return {r["agent"]: r for r in fr["rows"]}


# --- spans arrive child first: runs in progress ------------------------------------------------------

def test_calls_before_their_agent_span_are_a_run_in_progress(tmp_path):
    t = Trace("a" * 32)
    a = t.agent("agent-a", 0, 300)
    t.chat(10, a)
    t.tool("search", 20, a)
    t.chat(30, a)
    p = tmp_path / "traces.jsonl"
    early = [s for s in t.spans if s["spanId"] != a]
    write_lines(p, [doc_of(early)])
    w = live.TraceWatch([str(p)], "otel")
    fr = frame(w, 200)
    assert list(rows(fr)) == [otel.OPEN_RUN]
    r = rows(fr)[otel.OPEN_RUN]
    assert r["room"] == "svc" and r["state"] == "working" and fr["office"]["calls"] == 2
    write_lines(p, [doc_of([s for s in t.spans if s["spanId"] == a])], mode="a")  # the agent span ends
    fr = frame(w, 400)
    assert list(rows(fr)) == ["agent-a"] and rows(fr)["agent-a"]["last"] == "(text)"
    assert fr["office"]["calls"] == 2


def test_several_runs_in_progress_share_one_row_with_their_count(tmp_path):
    spans = []
    for i in range(3):
        t = Trace(f"{i + 1:032x}")
        a = t.agent(f"agent-{i}", 0, 900)
        t.chat(10 + i, a)
        t.tool("search", 15 + i, a)
        spans += [s for s in t.spans if s["spanId"] != a]
    p = tmp_path / "t.jsonl"
    write_lines(p, [doc_of(spans)])
    fr = frame(live.TraceWatch([str(p)], "otel"), 100)
    assert [r["agent"] for r in fr["rows"]] == [f"{otel.OPEN_RUN} (3)"]
    assert fr["rows"][0]["last"] == "search"


def test_a_call_with_no_parent_is_unmapped_not_in_progress(tmp_path):
    t = Trace("b" * 32)
    t.chat(10, None)
    p = tmp_path / "t.jsonl"
    write_lines(p, [doc(t)])
    assert list(rows(frame(live.TraceWatch([str(p)], "otel"), 100))) == [otel.NO_AGENT]


def test_report_grouping_is_unchanged_without_open_runs():
    t = Trace("c" * 32)
    a = t.agent("agent-a", 0, 300)
    t.chat(10, a)
    early = otel.doc_spans(doc_of([s for s in t.spans if s["spanId"] != a]), {})
    assert [r["agent"] for r in otel.calls_from_spans(early)] == [otel.NO_AGENT]
    assert [r["agent"] for r in otel.calls_from_spans(early, open_runs=True)] == [otel.OPEN_RUN]


# --- the oracle: watch --once --now T equals report for the closed hour --------------------------------

def _assert_matches(fr, r):
    g = r["groups"]["office"]
    assert fr["office"]["calls"] == g["calls"]
    assert fr["office"]["cost"] == pytest.approx(sum(g["cost"].values()), abs=1e-9)
    assert fr["office"]["tokens"] == pytest.approx(sum(g["tokens"].values()))
    want = {k.split(":", 1)[1].split(" | ")[0]: v for k, v in r["groups"].items() if k.startswith("agent:")}
    got = rows(fr)
    assert set(got) == set(want)
    for name, row in got.items():
        assert row["cost"] == pytest.approx(sum(want[name]["cost"].values()), abs=1e-9), name
        assert row["tokens"] == pytest.approx(sum(want[name]["tokens"].values())), name


@pytest.mark.parametrize("until_sec", [3600, 5000, 7300])
def test_otel_fixed_now_matches_report(tmp_path, until_sec):
    traces = office_traces()
    p = tmp_path / "traces.jsonl"
    ordered = spans_by_end(*traces)
    write_lines(p, [doc_of(ordered[i:i + 7]) for i in range(0, len(ordered), 7)])  # many small exports
    fr = frame(live.TraceWatch([str(p)], "otel"), until_sec)
    r = otel.build_report_otel([str(p)], since=dt(until_sec - 3600), until=dt(until_sec))
    assert fr["office"]["calls"] > 0
    _assert_matches(fr, json.loads(json.dumps(r, default=list)))


def test_openai_agents_fixed_now_matches_report(tmp_path):
    exports = []
    for i in range(4):
        e = oai.Export(trace_id=f"trace_{i}", workflow="Support")
        e.items = e.items[:1]
        base = i * 30
        tri = e.agent("triage", base, base + 10)
        e.generation(base + 1, tri)
        e.function("lookup_order", base + 3, tri)
        e.generation(base + 5, tri)
        e.handoff("triage", "billing", base + 7)
        bill = e.agent("billing", base + 11, base + 20)
        e.response(base + 12, bill)
        exports.append(e)
    p = oai.write(str(tmp_path), *exports)
    now = datetime(2026, 12, 1, 11, 0, 30, tzinfo=timezone.utc)
    w = live.TraceWatch([p], "openai_agents")
    fr = w.tick(int(now.timestamp() * 1000))
    r = otel.build_report_otel([p], since=now - timedelta(minutes=60), until=now,
                               loader=openai_agents.load_spans, source=openai_agents.SOURCE)
    r = json.loads(json.dumps(r, default=list))
    assert r["groups"]["office"]["calls"] == 9          # trace 0 is before the window
    _assert_matches(fr, r)
    assert CANARY not in live.frame_text(fr) and oai.CANARY not in live.frame_html(fr, 30)


def test_openai_agents_start_records_name_a_run_and_count_once(tmp_path):
    e = oai.Export()
    e.items = e.items[:1]
    tri = e.agent("triage", 0, 10)
    start = dict(e.items[-1], ended_at=None)
    end = e.items.pop()
    e.items.append(start)                     # written at the start of the run ...
    e.generation(1, tri)
    e.function("lookup_order", 3, tri)
    p = oai.write(str(tmp_path), e)
    now = int(datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc).timestamp() * 1000)
    w = live.TraceWatch([p], "openai_agents")
    assert list(rows(w.tick(now))) == ["triage"]          # named while it runs
    with open(p, "a") as fh:
        fh.write(json.dumps(end) + "\n")      # ... and again at its end
    fr = w.tick(now)
    assert list(rows(fr)) == ["triage"] and fr["office"]["calls"] == 1
    r = otel.build_report_otel([p], loader=openai_agents.load_spans, source=openai_agents.SOURCE)
    assert r["groups"]["office"]["calls"] == 1 and "agent:triage | Support" in r["groups"]


def test_example_processor_writes_agent_spans_at_start(tmp_path):
    mod = oai.ExampleProcessor().load()

    class Obj:
        def __init__(self, data):
            self.data = data

        def export(self):
            return self.data

    path = str(tmp_path / "out.jsonl")
    proc = mod.JsonlTraceFile(path)
    e = oai.support_export()
    for item in e.items:
        if item["object"] == "trace":
            proc.on_trace_start(Obj(item))
        else:
            proc.on_span_start(Obj(dict(item, ended_at=None)))
            proc.on_span_end(Obj(item))
    with open(path) as fh:
        written = [json.loads(x) for x in fh]
    assert sum(1 for x in written if x.get("ended_at") is None and x["object"] == "trace.span") == 2  # agents only
    r = otel.build_report_otel([path], loader=openai_agents.load_spans, source=openai_agents.SOURCE)
    assert r["groups"]["office"]["calls"] == 3 and "triage -> billing" in r["pairs"]


# --- incremental reads -----------------------------------------------------------------------------

def test_half_lines_and_a_split_multibyte_character(tmp_path):
    t = Trace("d" * 32)
    a = t.agent("agent-é", 0, 50)
    t.chat(10, a)
    data = (json.dumps(doc(t), ensure_ascii=False) + "\n").encode()
    p = tmp_path / "t.jsonl"
    p.write_bytes(b"")
    w = live.TraceWatch([str(p)], "otel")
    cut = data.index("é".encode()) + 1          # inside the two bytes of é
    with open(p, "ab") as fh:
        fh.write(data[:cut])
    assert frame(w, 60)["office"]["calls"] == 0
    with open(p, "ab") as fh:
        fh.write(data[cut:])
    fr = frame(w, 60)
    assert list(rows(fr)) == ["agent-é"] and fr["office"]["calls"] == 1


def test_truncated_or_replaced_file_is_read_again(tmp_path):
    t1, t2 = Trace("e" * 32), Trace("f" * 32)
    for t in (t1, t2):
        a = t.agent("agent-x", 0, 50)
        t.chat(10, a)
    p = tmp_path / "t.jsonl"
    write_lines(p, [doc(t1), doc(t2)])
    w = live.TraceWatch([str(p)], "otel")
    assert frame(w, 60)["office"]["calls"] == 2
    write_lines(p, [doc(t1)])                   # shorter: read again, t2's spans dropped
    assert frame(w, 60)["office"]["calls"] == 1
    q = tmp_path / "new.jsonl"
    write_lines(q, [doc(t2)])
    os.replace(q, p)                            # a new inode
    fr = frame(w, 60)
    assert fr["office"]["calls"] == 1 and set(w.spans) == {"f" * 32}


def test_single_document_file_rewritten_whole(tmp_path):
    traces = office_traces(2)
    p = tmp_path / "t.json"
    p.write_text(json.dumps(doc(traces[0]), indent=1))  # pretty-printed: not JSON lines
    w = live.TraceWatch([str(p)], "otel")
    n1 = frame(w, 3000)["office"]["calls"]
    p.write_text(json.dumps(doc(*traces), indent=1))
    fr = frame(w, 3000)
    r = otel.build_report_otel([str(p)], since=dt(0), until=dt(3000))
    assert 0 < n1 < fr["office"]["calls"] == r["groups"]["office"]["calls"]


def test_a_trace_spread_over_two_files_and_a_folder(tmp_path):
    t = Trace("1" * 32)
    a = t.agent("agent-a", 0, 50)
    t.chat(10, a)
    t.tool("search", 12, a)
    d = tmp_path / "exports"
    d.mkdir()
    write_lines(d / "1.jsonl", [doc_of([s for s in t.spans if s["spanId"] != a])])
    write_lines(d / "2.jsonl", [doc_of([s for s in t.spans if s["spanId"] == a])])
    fr = frame(live.TraceWatch([str(d)], "otel"), 60)
    assert list(rows(fr)) == ["agent-a"] and rows(fr)["agent-a"]["last"] == "search"


def test_traces_leave_memory_with_the_window_and_unchanged_ones_are_not_redone(tmp_path, monkeypatch):
    traces = office_traces(3)
    p = tmp_path / "t.jsonl"
    write_lines(p, [doc(*traces)])
    w = live.TraceWatch([str(p)], "otel")
    redone = []
    real = w._calls
    monkeypatch.setattr(w, "_calls", lambda tid: redone.append(tid) or real(tid))
    frame(w, 4500)
    assert len(redone) == 3
    frame(w, 4510)
    assert len(redone) == 3                     # nothing new: nothing recomputed
    frame(w, 4500 + 7200)
    assert not w.spans and not w.calls


def test_deleted_file_keeps_its_spans_until_they_age_out(tmp_path):
    t = Trace("2" * 32)
    a = t.agent("agent-a", 0, 50)
    t.chat(10, a)
    p = tmp_path / "t.jsonl"
    write_lines(p, [doc(t)])
    w = live.TraceWatch([str(p)], "otel")
    assert frame(w, 60)["office"]["calls"] == 1
    os.remove(p)
    assert frame(w, 60)["office"]["calls"] == 1 and not w.readers


# --- privacy and the page ----------------------------------------------------------------------------

def test_no_prompt_tool_argument_or_span_name_text_in_frames(tmp_path):
    t = Trace("3" * 32)
    a = t.agent("<script>alert(1)</script>", 0, 50)
    t.chat(10, a, gen_ai__prompt=CANARY, gen_ai__input__messages=CANARY)
    t.span(f"execute_tool {CANARY}", 12, 13, a, gen_ai__operation__name="execute_tool",
           gen_ai__tool__arguments=CANARY)                          # no tool name attribute: the span name
    t.chat(14, a)
    t.tool("<img src=x>", 15, a, gen_ai__tool__call__arguments=CANARY)
    p = tmp_path / "t.jsonl"
    write_lines(p, [doc(t)])
    fr = frame(live.TraceWatch([str(p)], "otel"), 60)
    text, page = live.frame_text(fr), live.frame_html(fr, 30)
    assert fr["office"]["calls"] == 2
    assert CANARY not in text and CANARY not in page
    assert "<script>" not in page and "&lt;script&gt;" in page and "<img" not in page
    assert rows(fr)["<script>alert(1)</script>"]["last"] == "tool"


@pytest.mark.parametrize("name,shown", [("search", "search"), ("handoff to billing", "handoff to billing"),
                                         ("get_weather.v2", "get_weather.v2"), ("rm -rf /", "tool"),
                                         ("a b c d e", "tool"), ("x" * 60, "x" * 39 + "…"), ("", "tool")])
def test_trace_tool_names(name, shown):
    assert live.trace_tool(name) == shown


# --- the command line --------------------------------------------------------------------------------

def test_cli_once_fixed_now_and_errors(tmp_path, capsys):
    p = tmp_path / "t.jsonl"
    write_lines(p, [doc(*office_traces(2))])
    cli.main(["watch", "--once", "--no-config", "--otel", str(p), "--now", dt(3000).isoformat()])
    out = capsys.readouterr()
    assert "model calls" in out.out and "reading 1 trace file" in out.err and "side costs" not in out.out
    cli.main(["watch", "--once", "--no-config", "--otel", str(p), "--now", dt(30000).isoformat()])
    assert "No model calls in the last 60 minutes." in capsys.readouterr().out   # exit 0
    for argv, msg in ((["--otel", str(tmp_path / "none")], "no such file"),
                      (["--otel", str(p), "--claude-code"], "use only one of"),
                      (["--otel", str(p), "--scope", "all"], "--scope applies")):
        with pytest.raises(SystemExit) as e:
            cli.main(["watch", "--once", "--no-config", *argv])
        assert e.value.code == 2 and msg in capsys.readouterr().err


FAKE_RUN = textwrap.dedent("""
    import json, os, sys, time, urllib.request
    sys.path.insert(0, {here!r})
    from test_otel import Trace, doc
    import test_otel
    test_otel.T0 = int(time.time() * 1e9)
    t = Trace("9" * 32)
    a = t.agent("agent-live", 0, 2.5)
    t.chat(0.1, a)
    t.tool("search", 0.2, a)

    def send(spans):
        d = doc(t); d["resourceSpans"][0]["scopeSpans"][0]["spans"] = spans
        req = urllib.request.Request(os.environ["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"], data=json.dumps(d).encode(),
                                     headers={{"Content-Type": "application/json"}})
        urllib.request.urlopen(req, timeout=10).read()

    send([s for s in t.spans if s["spanId"] != a])
    print("child output stays on stdout", flush=True)
    time.sleep(2.6)
    send([s for s in t.spans if s["spanId"] == a])
    time.sleep(1.3)
    sys.exit(3)
""")


def test_record_watch_prints_frames_to_stderr_and_keeps_the_report(tmp_path, capfd):
    script = tmp_path / "run.py"
    script.write_text(FAKE_RUN.format(here=HERE))
    out_dir, page = tmp_path / "out", tmp_path / "live.html"
    with pytest.raises(SystemExit) as e:
        cli.main(["record", "--out-dir", str(out_dir), "--no-config", "--wait", "0", "--watch", "--every", "1",
                  "--html", str(page), "--protocol", "http/json", "--", sys.executable, str(script)])
    assert e.value.code == 3                    # the command's exit code
    out, err = capfd.readouterr()
    assert "child output stays on stdout" in out and "── tokensplit watch" not in out
    frames = err.split("── tokensplit watch")[1:]
    assert len(frames) >= 2 and "\x1b[2J" not in err  # never clears the command's screen
    assert any(otel.OPEN_RUN in f for f in frames) and "agent-live" in frames[-1]
    report = json.loads((out_dir / "report.json").read_text())
    assert report["groups"]["office"]["calls"] == 1 and "agent:agent-live | svc" in report["groups"]
    assert 'http-equiv=refresh content="1"' in page.read_text()


def test_record_watch_never_costs_the_run(tmp_path, capfd, monkeypatch):
    monkeypatch.setattr(live.TraceWatch, "tick", lambda self, now_ms=None: 1 / 0)
    script = tmp_path / "run.py"
    script.write_text(FAKE_RUN.format(here=HERE))
    with pytest.raises(SystemExit) as e:
        cli.main(["record", "--out-dir", str(tmp_path / "o"), "--no-config", "--wait", "0", "--watch", "--every", "1",
                  "--protocol", "http/json", "--", sys.executable, str(script)])
    assert e.value.code == 3
    err = capfd.readouterr().err
    assert err.count("live view stopped (ZeroDivisionError") == 1
    assert (tmp_path / "o" / "report.json").exists()


@pytest.mark.parametrize("shape", ["list-one-line", "list-pretty", "data-one-line"])
def test_openai_agents_whole_exports_in_any_shape(tmp_path, shape):
    items = oai.support_export().items
    body = {"list-one-line": json.dumps(items) + "\n", "list-pretty": json.dumps(items, indent=1),
            "data-one-line": json.dumps({"data": items}) + "\n"}[shape]
    p = tmp_path / "export.json"
    p.write_text(body)
    now = int(datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc).timestamp() * 1000)
    fr = live.TraceWatch([str(p)], "openai_agents").tick(now)
    r = otel.build_report_otel([str(p)], loader=openai_agents.load_spans, source=openai_agents.SOURCE)
    assert fr["office"]["calls"] == r["groups"]["office"]["calls"] == 3
