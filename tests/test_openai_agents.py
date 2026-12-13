# SPDX-License-Identifier: Apache-2.0
"""Tests for the OpenAI Agents SDK adapter (issue #6). All traces are synthetic."""
import importlib.util, io, json, os, sys, tempfile, types, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from tokensplit import attribute, cli, compare, openai_agents, otel, quality, report_html, summary  # noqa: E402

CANARY = "CANARY-oai-51c2"
SONNET = "claude-sonnet-5-5"


def ts(sec):
    return f"2026-12-01T10:{sec // 60:02d}:{sec % 60:02d}.000000+00:00"


class Export:
    """Builds SDK-style export lines (Trace.export() / Span.export())."""
    def __init__(self, trace_id="trace_1", workflow="Support"):
        self.tid, self.items, self.n = trace_id, [{"object": "trace", "id": trace_id, "workflow_name": workflow,
                                                  "group_id": None, "metadata": None}], 0

    def span(self, data, start, end, parent=None):
        self.n += 1
        sid = f"span_{self.tid}_{self.n}"
        self.items.append({"object": "trace.span", "id": sid, "trace_id": self.tid, "parent_id": parent,
                           "started_at": ts(start), "ended_at": ts(end), "span_data": data, "error": None})
        return sid

    def agent(self, name, start, end, parent=None):
        return self.span({"type": "agent", "name": name, "handoffs": [], "tools": [], "output_type": "str"},
                         start, end, parent)

    def generation(self, start, parent, model=SONNET, inp=1000, out=100, cached=0):
        return self.span({"type": "generation", "input": [{"role": "user", "content": CANARY}],
                          "output": [{"content": CANARY}], "model": model, "model_config": {},
                          "usage": {"input_tokens": inp, "output_tokens": out,
                                    "input_tokens_details": {"cached_tokens": cached}}}, start, start + 1, parent)

    def response(self, start, parent, inp=500, out=50):
        return self.span({"type": "response", "response_id": "resp_1",
                          "usage": {"requests": 1, "input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
                                    "input_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 0},
                                    "output_tokens_details": {"reasoning_tokens": 0}}}, start, start + 1, parent)

    def function(self, name, start, parent, end=None):
        return self.span({"type": "function", "name": name, "input": CANARY, "output": CANARY, "mcp_data": None},
                         start, end or start + 1, parent)

    def handoff(self, src, dst, start, parent=None):
        return self.span({"type": "handoff", "from_agent": src, "to_agent": dst}, start, start + 1, parent)


def support_export():
    """triage looks something up, hands off to billing (handoff span at the trace root), billing answers."""
    e = Export()
    tri = e.agent("triage", 0, 10)
    e.generation(1, tri)
    e.function("lookup_order", 3, tri)
    e.generation(5, tri)
    e.handoff("triage", "billing", 7)                     # SDK may put the handoff outside the agent span
    bill = e.agent("billing", 11, 20)
    e.response(12, bill)                                  # Responses API: no model in the export
    e.function("refund", 14, bill)
    return e


def write(d, *exports, jsonl=True):
    p = os.path.join(d, "traces.jsonl" if jsonl else "traces.json")
    items = [i for e in exports for i in e.items]
    with open(p, "w") as fh:
        fh.write("\n".join(json.dumps(i) for i in items) + "\n" if jsonl else json.dumps(items))
    return p


def report(*exports, jsonl=True):
    with tempfile.TemporaryDirectory() as d:
        r = otel.build_report_otel([write(d, *exports, jsonl=jsonl)], loader=openai_agents.load_spans,
                                   source=openai_agents.SOURCE)
    return json.loads(json.dumps(r, default=list))


def calls(*exports):
    with tempfile.TemporaryDirectory() as d:
        spans = openai_agents.load_spans([write(d, *exports)])
    return [(r["agent"], r["label"], r["sender"], r["room"])
            for r in sorted(otel.calls_from_spans(spans), key=lambda r: r["ts"])]


class Mapping(unittest.TestCase):
    def test_handoff_labels_and_sender(self):
        self.assertEqual(calls(support_export()), [
            ("triage", "work", None, "Support"),
            ("triage", "coordination", None, "Support"),          # its tool is the handoff
            ("billing", "work", "triage", "Support")])

    def test_handoff_inside_agent_span_too(self):
        e = Export()
        a = e.agent("a", 0, 10)
        e.generation(1, a)
        e.handoff("a", "b", 3, parent=a)
        e.generation(12, e.agent("b", 11, 20))
        self.assertEqual([(x[0], x[1], x[2]) for x in calls(e)], [("a", "coordination", None), ("b", "work", "a")])

    def test_agent_as_tool(self):
        e = Export()
        boss = e.agent("boss", 0, 30)
        e.generation(1, boss)
        tool = e.function("translator", 3, boss, end=20)
        e.generation(5, e.agent("translator", 4, 19, tool))
        e.generation(21, boss)
        self.assertEqual([(x[0], x[1], x[2]) for x in calls(e)], [
            ("boss", "coordination", None), ("translator", "work", "boss"), ("boss", "work", None)])

    def test_usage_and_prices(self):
        r = report(support_export())
        q = r["quality"]
        self.assertEqual(q["calls"], 3)
        self.assertEqual(q["calls_unpriced"], 1)               # the response span has no model
        self.assertEqual(q["unpriced_models"], {"other": 1})
        off = r["groups"]["office"]
        self.assertEqual(sum(off["tokens"].values()), 1100 + 1100 + 550)
        # sonnet 5.5: $2 in / $10 out per million; both generation calls, no cache
        self.assertAlmostEqual(sum(off["cost"].values()), 2 * (1000 * 2 + 100 * 10) / 1e6)
        self.assertEqual(r["pairs"]["triage -> billing"]["tokens"], 550)

    def test_cached_tokens(self):
        e = Export()
        e.generation(1, e.agent("a", 0, 5), inp=1000, out=0, cached=800)
        off = report(e)["groups"]["office"]
        self.assertAlmostEqual(off["cost"]["work"], (200 * 2 + 800 * 0.1) / 1e6)  # Sonnet 5.5 cache reads: $0.10 (#66)

    def test_json_array_file_and_bad_lines(self):
        self.assertEqual(report(support_export(), jsonl=False)["quality"]["calls"], 3)
        with tempfile.TemporaryDirectory() as d:
            p = write(d, support_export())
            with open(p, "a") as fh:
                fh.write("{broken\n" + json.dumps({"object": "something else"}) + "\n")
            r = otel.build_report_otel([p], loader=openai_agents.load_spans, source=openai_agents.SOURCE)
        self.assertEqual(r["quality"]["otel_lines_unreadable"], 1)
        self.assertEqual(r["quality"]["otel_spans_unreadable"], 1)


class Report(unittest.TestCase):
    def test_source_html_quality_and_privacy(self):
        r = report(support_export(), Export("trace_2", "Sales"))
        self.assertEqual(r["source"], "openai_agents")
        doc = report_html.render_html(r)
        self.assertIn("from OpenAI Agents SDK traces", doc)
        self.assertNotIn(CANARY, json.dumps(r))
        self.assertNotIn(CANARY, doc)
        dq = quality.data_quality(r)
        self.assertEqual(dq["items"][0], {**dq["items"][0], "label": "Traces with model calls", "value": "1"})
        self.assertEqual(dq["estimates"][0]["key"], "not_measured")
        self.assertIn("OpenAI Agents SDK spans are first mapped onto the OpenTelemetry GenAI conventions", doc)
        for isomux_only in ("~/.isomux", "housekeeping sessions", "Claude Code transcripts"):
            self.assertNotIn(isomux_only, doc)


class Cli(unittest.TestCase):
    def test_report_never_touches_the_office(self):
        with tempfile.TemporaryDirectory() as d:
            p, out = write(d, support_export()), os.path.join(d, "r.json")
            boom = mock.Mock(side_effect=AssertionError("office API or ~/.isomux used"))
            with mock.patch.object(attribute, "load_agents", boom), \
                    mock.patch.object(attribute, "claude_projects", boom), redirect_stdout(io.StringIO()):
                cli.main(["report", "--openai-agents", p, "--json", out, "--out", "", "--no-config"])
            with open(out) as fh:
                self.assertEqual(json.load(fh)["source"], "openai_agents")

    def test_both_trace_flags_exit_2(self):
        with self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr", io.StringIO()):
            cli.main(["report", "--otel", "x", "--openai-agents", "y", "--out", "", "--no-config"])
        self.assertEqual(cm.exception.code, 2)


def gpt_export(work=(1000, 100), coord=(1000, 100), model="llama-4-maverick"):
    """All calls on one model (default: one with no built-in price): Triage hands off to Billing."""
    e = Export()
    tri = e.agent("Triage", 0, 10)
    e.generation(1, tri, model=model, inp=coord[0], out=coord[1])
    e.handoff("Triage", "Billing", 3, parent=tri)
    bill = e.agent("Billing", 11, 20)
    e.generation(12, bill, model=model, inp=work[0] * 3, out=work[1] * 3)
    return e


class Unpriced(unittest.TestCase):
    """QA on #6: with no prices for any model, shares come from tokens instead of all-zero dollars."""
    def test_cli_html_and_summary_show_token_shares(self):
        with tempfile.TemporaryDirectory() as d:
            p, out, html_out = write(d, gpt_export()), os.path.join(d, "r.json"), os.path.join(d, "r.html")
            with redirect_stdout(io.StringIO()):
                cli.main(["report", "--openai-agents", p, "--json", out, "--out", html_out, "--no-config"])
            with open(out) as fh:
                r = json.load(fh)
            with open(html_out) as fh:
                doc = fh.read()
            with redirect_stdout(io.StringIO()) as text:
                cli.main(["summary", out])
        self.assertEqual(sum(r["groups"]["office"]["cost"].values()), 0)
        self.assertEqual(report_html.measure(r), "tokens")
        self.assertIn("shares of tokens: no prices for these models", doc)
        self.assertIn("<b>25%</b> of tokens was coordination", doc)     # 1,100 of 4,400 tokens
        self.assertIn("<b>75%</b> was real work", doc)
        lines = text.getvalue().splitlines()
        self.assertEqual(len(lines), 5)
        # no "$0.00" when nothing has a price: it reads as free (#69)
        self.assertIn("2 model calls, 4,400 tokens (no prices for these models, so shares below are of tokens", lines[0])
        self.assertNotIn("$", lines[0])
        self.assertIn("tokensplit prices MODEL", lines[0])
        self.assertTrue(lines[1].startswith("Coordination 25% (25% talking to each other"), lines[1])
        self.assertTrue(lines[1].endswith("work 75%."), lines[1])
        self.assertNotIn("No model calls", text.getvalue())

    def test_summary_counts_calls_not_dollars(self):
        r = report(gpt_export())
        self.assertNotEqual(summary.summary_lines(r)[3], "1. No model calls in this period.")
        empty = report(Export())
        self.assertEqual(summary.summary_lines(empty)[3], "1. No model calls in this period.")

    def test_openai_models_have_built_in_dollars(self):
        """#86: an OpenAI Agents SDK export on gpt-4.1 shows dollars at OpenAI's list price."""
        r = report(gpt_export(model="gpt-4.1-2025-04-14"))  # a dated snapshot id, as the SDK reports it
        # 4,000 input and 400 output tokens at $2 / $8 per million
        self.assertAlmostEqual(sum(r["groups"]["office"]["cost"].values()), (4000 * 2 + 400 * 8) / 1e6)
        self.assertEqual(report_html.measure(r), "cost")
        self.assertNotIn("unpriced_models", r["quality"])
        self.assertIn("$", summary.summary_lines(r)[0])

    def test_priced_reports_keep_dollar_shares(self):
        r = report(support_export())  # some calls priced
        self.assertEqual(report_html.measure(r), "cost")
        self.assertNotIn("shares of tokens", report_html.render_html(r))

    def test_compare_uses_token_shares_when_neither_is_priced(self):
        a = report(gpt_export())
        b = report(gpt_export(work=(1000, 100), coord=(3000, 300)))
        c = compare.compare(a, b)
        self.assertEqual(c["share_basis"], "tokens")
        by = {x["bucket"]: x for x in c["buckets"]}
        self.assertAlmostEqual(by["coordination"]["share_a"], 25.0)
        self.assertAlmostEqual(by["coordination"]["share_b"], 50.0)
        self.assertIn("Share of tokens", compare.to_text(c))
        self.assertEqual(compare.compare(a, report(support_export()))["share_basis"], "cost")


class ExampleProcessor(unittest.TestCase):
    """examples/openai_agents_jsonl.py, run against a stand-in for the SDK's tracing module."""
    def load(self):
        class TracingProcessor:
            pass
        fake = types.ModuleType("agents.tracing")
        fake.TracingProcessor = TracingProcessor
        with mock.patch.dict(sys.modules, {"agents": types.ModuleType("agents"), "agents.tracing": fake}):
            spec = importlib.util.spec_from_file_location("openai_agents_jsonl",
                                                          os.path.join(REPO, "examples", "openai_agents_jsonl.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        return mod

    def test_writes_only_what_tokensplit_needs(self):
        mod = self.load()
        e = support_export()

        class Obj:
            def __init__(self, data):
                self.data = data

            def export(self):
                return self.data

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "out.jsonl")
            proc = mod.JsonlTraceFile(path)
            for item in e.items:
                (proc.on_trace_start if item["object"] == "trace" else proc.on_span_end)(Obj(item))
            with open(path) as fh:
                text = fh.read()
            self.assertNotIn(CANARY, text)
            r = otel.build_report_otel([path], loader=openai_agents.load_spans, source=openai_agents.SOURCE)
        self.assertEqual(r["quality"]["calls"], 3)
        self.assertIn("triage -> billing", r["pairs"])


if __name__ == "__main__":
    unittest.main()
