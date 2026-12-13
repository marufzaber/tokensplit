# SPDX-License-Identifier: Apache-2.0
"""Tests for the OpenTelemetry adapter (issue #5). All traces are synthetic."""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tokensplit import attribute, cli, otel, overrides, quality, report_html, summary  # noqa: E402

T0 = 1764583200 * 10**9  # 2025-12-01T10:00:00Z in ns
OPUS = "claude-opus-5-5"


def av(v):
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}  # OTLP/JSON encodes ints as strings
    if isinstance(v, float):
        return {"doubleValue": v}
    return {"stringValue": v}


class Trace:
    """Builds one trace; times are seconds after T0."""
    def __init__(self, tid):
        self.tid, self.spans, self.n = tid, [], 0

    def span(self, name, start, end, parent=None, **attrs):
        self.n += 1
        sid = f"{self.tid[-4:]}{self.n:012x}"
        self.spans.append({"traceId": self.tid, "spanId": sid, "parentSpanId": parent or "", "name": name,
                           "kind": 1, "startTimeUnixNano": str(T0 + int(start * 1e9)),
                           "endTimeUnixNano": str(T0 + int(end * 1e9)),
                           "attributes": [{"key": k.replace("__", "."), "value": av(v)} for k, v in attrs.items()]})
        return sid

    def agent(self, name, start, end, parent=None, **kw):
        return self.span(f"invoke_agent {name}", start, end, parent, gen_ai__operation__name="invoke_agent",
                         gen_ai__agent__name=name, **kw)

    def chat(self, start, parent, inp=1000, out=100, model=OPUS, **kw):
        return self.span(f"chat {model}", start, start + 1, parent, gen_ai__operation__name="chat",
                         gen_ai__request__model=model, gen_ai__usage__input_tokens=inp,
                         gen_ai__usage__output_tokens=out, **kw)

    def tool(self, name, start, parent, end=None, **kw):
        return self.span(f"execute_tool {name}", start, end or start + 1, parent,
                         gen_ai__operation__name="execute_tool", gen_ai__tool__name=name, **kw)


def doc(*traces, service="svc"):
    return {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": av(service)}]},
                               "scopeSpans": [{"scope": {"name": "test"},
                                               "spans": [s for t in traces for s in t.spans]}]}]}


def office_trace():
    """Runner with agent-a (search, then pass_control to agent-b), and agent-b answering."""
    t = Trace("a" * 32)
    run = t.span("invoke_runner", 0, 100, gen_ai__operation__name="invoke_runner")
    a = t.agent("agent-a", 1, 50, run)
    t.chat(2, a)                                                   # -> search: work
    t.tool("search", 4, a)
    t.chat(6, a)                                                   # -> transfer: coordination
    t.tool("transfer_to_agent_b", 8, a, gen_ai__transfer__mode="pass_control",
           gen_ai__transfer__target__name="agent-b")
    b = t.agent("agent-b", 51, 99, run)
    t.chat(52, b, inp=2000, out=200)                               # answer: work, caused by agent-a
    return t


def agent_tool_trace():
    """root_agent calls weather_specialist as a tool (return_to_caller)."""
    t = Trace("b" * 32)
    root = t.agent("root_agent", 0, 60)
    t.chat(1, root)
    tool = t.tool("weather_specialist", 3, root, end=40, gen_ai__transfer__mode="return_to_caller",
                  gen_ai__transfer__target__name="weather_specialist")
    w = t.agent("weather_specialist", 4, 39, tool)
    t.chat(5, w, inp=500, out=50)
    t.tool("get_weather", 7, w)
    t.chat(41, root)                                               # final answer: work
    return t


def run_report(*traces, **kw):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "traces.json")
        with open(p, "w") as fh:
            json.dump(doc(*traces), fh)
        return json.loads(json.dumps(otel.build_report_otel([p], **kw), default=list))


def labels(*traces):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.json")
        with open(p, "w") as fh:
            json.dump(doc(*traces), fh)
        spans = otel.load_spans([p])
    return [(r["agent"], r["label"], r["sender"]) for r in sorted(otel.calls_from_spans(spans), key=lambda r: r["ts"])]


class Labels(unittest.TestCase):
    def test_pass_control_handoff(self):
        self.assertEqual(labels(office_trace()), [
            ("agent-a", "work", None), ("agent-a", "coordination", None), ("agent-b", "work", "agent-a")])

    def test_agent_as_tool(self):
        self.assertEqual(labels(agent_tool_trace()), [
            ("root_agent", "coordination", None), ("weather_specialist", "work", "root_agent"),
            ("root_agent", "work", None)])

    def test_agent_as_tool_without_transfer_attributes(self):
        t = Trace("c" * 32)
        root = t.agent("root", 0, 60)
        t.chat(1, root)
        tool = t.tool("helper", 3, root, end=40)
        t.chat(5, t.agent("helper", 4, 39, tool))
        self.assertEqual(labels(t), [("root", "coordination", None), ("helper", "work", "root")])

    def test_mixed_and_plan(self):
        t = Trace("d" * 32)
        a = t.agent("a", 0, 60)
        plan = t.span("plan a", 1, 5, a, gen_ai__operation__name="plan")
        t.chat(2, plan)                                            # planning: coordination
        t.chat(10, a)                                              # work tool + hand-off: mixed
        t.tool("edit", 12, a)
        t.tool("transfer_to_b", 13, a, gen_ai__transfer__target__name="b")
        self.assertEqual([x[1] for x in labels(t)], ["coordination", "mixed"])

    def test_no_agent_span(self):
        t = Trace("e" * 32)
        t.chat(1, None)
        self.assertEqual(labels(t), [(otel.NO_AGENT, "work", None)])


class Tokens(unittest.TestCase):
    def test_cache_tokens_and_cost(self):
        t = Trace("f" * 32)
        a = t.agent("a", 0, 10)
        t.chat(1, a, inp=1000, out=50, gen_ai__usage__cache_read__input_tokens=600,
               gen_ai__usage__cache_write__input_tokens=100)
        r = run_report(t)
        off = r["groups"]["office"]
        self.assertEqual(sum(off["tokens"].values()), 1050)
        self.assertAlmostEqual(off["cost"]["work"], (300 * 4 + 50 * 20 + 600 * 0.2 + 100 * 5) / 1e6)

    def test_agent_usage_not_double_counted(self):
        t = Trace("1" * 32)
        a = t.agent("a", 0, 10, gen_ai__usage__input_tokens=999999, gen_ai__usage__output_tokens=999999)
        t.chat(1, a, inp=100, out=10)
        r = run_report(t)
        self.assertEqual(sum(r["groups"]["office"]["tokens"].values()), 110)
        self.assertNotIn("calls_agent_level", r["quality"])

    def test_agent_level_usage_when_calls_have_none(self):
        t = Trace("2" * 32)
        a = t.agent("a", 0, 10, gen_ai__request__model=OPUS, gen_ai__usage__input_tokens=400,
                    gen_ai__usage__output_tokens=40)
        t.span("chat x", 1, 2, a, gen_ai__operation__name="chat")  # no usage attributes
        t.tool("transfer", 3, a, gen_ai__transfer__mode="pass_control", gen_ai__transfer__target__name="b")
        r = run_report(t)
        self.assertEqual(r["quality"]["calls_agent_level"], 1)
        self.assertEqual(r["groups"]["office"]["tokens"]["coordination"], 440)

    def test_unpriced_model(self):
        t = Trace("3" * 32)
        t.chat(1, t.agent("a", 0, 10), model="llama-4-maverick")
        r = run_report(t)
        self.assertEqual(r["quality"]["calls_unpriced"], 1)
        self.assertEqual(r["quality"]["unpriced_models"], {"llama-4-maverick": 1})
        self.assertEqual(sum(r["groups"]["office"]["cost"].values()), 0)


class Report(unittest.TestCase):
    def test_shape_groups_and_pairs(self):
        r = run_report(office_trace(), agent_tool_trace())
        self.assertEqual(r["source"], "otel")
        self.assertEqual(r["quality"]["calls"], 6)
        self.assertEqual(r["quality"]["sessions_total"], 2)
        self.assertEqual(r["quality"]["sessions_unmapped"], 0)
        self.assertIn("agent:agent-b | invoke_runner", r["groups"])
        self.assertIn("agent:weather_specialist | svc", r["groups"])  # no workflow: service.name
        self.assertEqual(set(r["pairs"]), {"agent-a -> agent-b", "root_agent -> weather_specialist"})
        self.assertEqual(r["pairs"]["agent-a -> agent-b"]["tokens"], 2200)
        off = r["groups"]["office"]
        for b in ("base_overhead", "coordination_carry", "waste", "stall"):
            self.assertEqual(off["cost"][b], 0.0, b)
        self.assertEqual(r["window"]["label"], "All spans in the trace files")
        self.assertEqual(r["days"], 1)

    def test_window(self):
        t = office_trace()
        until = datetime.fromtimestamp(T0 / 1e9 + 30, timezone.utc)
        r = run_report(t, until=until, days=1)
        self.assertEqual(r["quality"]["calls"], 2)  # agent-b's call at +52s is outside
        since = datetime.fromtimestamp(T0 / 1e9 + 30, timezone.utc)
        self.assertEqual(run_report(t, since=since, label="x")["quality"]["calls"], 1)

    def test_overrides(self):
        ov = overrides.parse({"tools": {"search": "coordination"}, "agents": {"agent-b": "monitoring"}})
        r = run_report(office_trace(), overrides=ov)
        off = r["groups"]["office"]["cost"]
        self.assertEqual(off["work"], 0.0)
        hits = {x["match"]: x["hits"] for x in r["overrides"]["rules"]}
        self.assertEqual(hits, {"search": 1, "agent-b": 1})

    def test_files_dirs_jsonl_and_bad_lines(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "sub"))
            with open(os.path.join(d, "sub", "x.jsonl"), "w") as fh:
                fh.write(json.dumps(doc(office_trace())) + "\n{not json\n\n" + json.dumps(doc(agent_tool_trace())) + "\n")
            r = otel.build_report_otel([d])
        self.assertEqual(r["quality"]["calls"], 6)
        self.assertEqual(r["quality"]["otel_lines_unreadable"], 1)
        with self.assertRaises(otel.OtelError):
            otel.build_report_otel(["/nonexistent/traces.json"])

    def test_empty(self):
        r = run_report()
        self.assertEqual(r["quality"]["calls"] if "calls" in r["quality"] else 0, 0)
        self.assertEqual(len(summary.summary_lines(r)), 5)

    def test_html_and_summary(self):
        r = run_report(office_trace(), agent_tool_trace())
        doc_html = report_html.render_html(r)
        self.assertIn("from OpenTelemetry traces", doc_html)
        lines = summary.summary_lines(r, cli._findings_fn())
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[0].startswith("All spans in the trace files: $"))


class Quality(unittest.TestCase):
    """#1: the data-quality box speaks about traces, not ~/.isomux."""
    def box(self, *traces):
        r = run_report(*traces)
        return r, quality.data_quality(r)

    def test_clean_report(self):
        r, dq = self.box(office_trace(), agent_tool_trace())
        keys = [i["key"] for i in dq["items"]]
        self.assertEqual(keys, ["sessions", "unmapped", "unpriced"])
        self.assertEqual(dq["items"][0]["label"], "Traces with model calls")
        self.assertEqual(dq["score_pct"], 100)
        self.assertEqual([e["key"] for e in dq["estimates"]], ["not_measured", "cost", "split"])
        text = json.dumps(dq) + report_html.render_html(r)
        for isomux_only in ("~/.isomux", "housekeeping", "ISOMUX_AGENT_TOKEN", "first prompt"):
            self.assertNotIn(isomux_only, text)

    def test_gaps_have_trace_tips(self):
        t = Trace("5" * 32)
        t.chat(1, None)                                                 # no agent span: unmapped
        t.chat(5, t.agent("g", 4, 9), model="llama-4-maverick")                   # unpriced
        a = t.agent("a", 10, 20, gen_ai__request__model=OPUS, gen_ai__usage__input_tokens=1000,
                    gen_ai__usage__output_tokens=100)                    # agent-level usage only
        t.span("chat x", 11, 12, a, gen_ai__operation__name="chat")
        _, dq = self.box(t)
        items = {i["key"]: i for i in dq["items"]}
        self.assertIn("invoke_agent", items["unmapped"]["tip"])
        self.assertIn("--prices", items["unpriced"]["tip"])
        self.assertEqual(items["agent_level"]["value"], "1")
        self.assertEqual(dq["score_pct"], int(100 * 0.5 * (2 / 3)))  # half the spend unmapped, 1 of 3 unpriced

    def test_empty_and_unreadable(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "x.jsonl"), "w") as fh:
                fh.write("{not json\n")
            r = otel.build_report_otel([d])
        dq = quality.data_quality(r)
        items = {i["key"]: i for i in dq["items"]}
        self.assertIn("--otel", items["sessions"]["tip"])
        self.assertFalse(items["unreadable"]["ok"])
        self.assertIsNone(dq["score_pct"])


class Cli(unittest.TestCase):
    def test_report_otel_never_touches_the_office(self):
        with tempfile.TemporaryDirectory() as d:
            p, out, html_out = (os.path.join(d, n) for n in ("t.json", "r.json", "r.html"))
            with open(p, "w") as fh:
                json.dump(doc(office_trace()), fh)
            boom = mock.Mock(side_effect=AssertionError("office API or ~/.isomux used"))
            with mock.patch.object(attribute, "load_agents", boom), \
                    mock.patch.object(attribute, "claude_projects", boom), redirect_stdout(io.StringIO()):
                cli.main(["report", "--otel", p, "--json", out, "--out", html_out, "--no-config"])
            with open(out) as fh:
                r = json.load(fh)
            self.assertEqual(r["quality"]["calls"], 3)
            self.assertTrue(os.path.getsize(html_out) > 0)

    def run_cli(self, d, traces, *args):
        p, out = os.path.join(d, "t.json"), os.path.join(d, "r.json")
        with open(p, "w") as fh:
            json.dump(doc(*traces), fh)
        with redirect_stdout(io.StringIO()):
            cli.main(["report", "--otel", p, "--json", out, "--out", "", "--no-config", *args])
        with open(out) as fh:
            return json.load(fh)

    def test_prices_apply_to_otel(self):
        with tempfile.TemporaryDirectory() as d:
            base = self.run_cli(d, [office_trace()])
            f = os.path.join(d, "p.json")
            with open(f, "w") as fh:
                json.dump({"as_of": "2027-01-01", "models": {OPUS: {
                    "input": 40, "output": 200, "cache_read": 2, "cache_write_5m": 50, "cache_write_1h": 80}}}, fh)
            dear = self.run_cli(d, [office_trace()], "--prices", f)
        self.assertEqual(set(base["prices"]), {"as_of", "source", "file", "overridden_models"})
        self.assertEqual(dear["prices"]["overridden_models"], [OPUS])
        total = lambda r: sum(r["groups"]["office"]["cost"].values())  # noqa: E731
        self.assertAlmostEqual(total(dear), 10 * total(base))

    def test_until_alone_means_14_days_before_it(self):
        day = 86400
        t = Trace("4" * 32)
        a = t.agent("a", 0, 61 * day)
        for d_ in (0, 30, 60):  # 2025-12-01, 2025-12-31, 2026-01-30
            t.chat(d_ * day, a)
        with tempfile.TemporaryDirectory() as d:
            every = self.run_cli(d, [t])
            until = self.run_cli(d, [t], "--until", "2026-01-31")
            both = self.run_cli(d, [t], "--days", "14", "--until", "2026-01-31")
        self.assertEqual((every["quality"]["calls"], every["days"]), (3, 60))
        self.assertEqual(every["window"]["label"], "All spans in the trace files")
        for r in (until, both):
            self.assertEqual((r["quality"]["calls"], r["days"], r["window"]["label"]),
                             (1, 14, "14 days to 2026-01-31"))

    def test_missing_path_exits_2(self):
        with self.assertRaises(SystemExit) as cm, redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            cli.main(["report", "--otel", "/nonexistent", "--out", "", "--no-config"])
        self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
