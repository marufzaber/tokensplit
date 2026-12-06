# SPDX-License-Identifier: Apache-2.0
"""Tests for time windows and `tokensplit compare` (issue #10)."""
import argparse, io, json, os, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tokensplit import attribute, cli, compare, report_html  # noqa: E402

FIXTURE_HOME = os.path.join(HERE, "fixtures", "home")
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
# fixture calls per day (UTC): Dec 1: 10, Dec 2: 7, Dec 3: 4, Dec 4: 2; one more on Nov 1


def run_report(d, *args):
    out = os.path.join(d, "r.json")
    with mock.patch.dict(os.environ, {"HOME": FIXTURE_HOME}), \
            mock.patch.object(attribute, "load_agents", lambda token: {}), \
            redirect_stdout(io.StringIO()):
        cli.main(["report", "--scope", "all", "--json", out, "--out", "", "--no-config", *args])
    with open(out) as fh:
        return json.load(fh)


def calls(r):
    return r["quality"].get("calls", 0)


class ParseTime(unittest.TestCase):
    def test_formats(self):
        utc = timezone.utc
        self.assertEqual(cli.parse_time("2026-12-02"), datetime(2026, 12, 2, tzinfo=utc))
        self.assertEqual(cli.parse_time("2026-12-02", end_of_day=True), datetime(2026, 12, 3, tzinfo=utc))
        self.assertEqual(cli.parse_time("2026-12-02T10:05"), datetime(2026, 12, 2, 10, 5, tzinfo=utc))
        self.assertEqual(cli.parse_time("2026-12-02T10:05:00Z"), datetime(2026, 12, 2, 10, 5, tzinfo=utc))
        self.assertEqual(cli.parse_time("2026-12-02T12:05:00+02:00"), datetime(2026, 12, 2, 10, 5, tzinfo=utc))
        # an explicit time is not stretched to the end of the day
        self.assertEqual(cli.parse_time("2026-12-02T10:05", end_of_day=True), datetime(2026, 12, 2, 10, 5, tzinfo=utc))
        with self.assertRaises(argparse.ArgumentTypeError):
            cli.parse_time("yesterday")


class Windows(unittest.TestCase):
    def test_build_report_windows(self):
        def n(**kw):
            return calls(attribute.build_report(home=FIXTURE_HOME, agents={}, now=NOW, **kw))
        utc = timezone.utc
        self.assertEqual(n(since=datetime(2026, 12, 2, tzinfo=utc), until=datetime(2026, 12, 3, tzinfo=utc)), 7)
        self.assertEqual(n(since=datetime(2026, 12, 3, tzinfo=utc)), 6)
        self.assertEqual(n(until=datetime(2026, 12, 2, tzinfo=utc)), 10)  # 14 days back from until
        self.assertEqual(n(days=1, until=datetime(2026, 12, 3, tzinfo=utc)), 7)
        # until is exclusive
        self.assertEqual(n(since=datetime(2026, 12, 2, 10, 10, tzinfo=utc),
                           until=datetime(2026, 12, 2, 10, 11, tzinfo=utc)), 1)

    def test_window_buckets_add_up(self):
        utc = timezone.utc
        cuts = [datetime(2026, 11, 1, tzinfo=utc), datetime(2026, 12, 2, tzinfo=utc),
                datetime(2026, 12, 3, 10, 2, tzinfo=utc), datetime(2026, 12, 6, tzinfo=utc)]
        parts = [attribute.build_report(home=FIXTURE_HOME, agents={}, now=NOW, since=s, until=u)
                 for s, u in zip(cuts, cuts[1:])]
        whole = attribute.build_report(home=FIXTURE_HOME, agents={}, now=NOW, since=cuts[0], until=cuts[-1])
        for b in attribute.BUCKETS:
            self.assertAlmostEqual(sum(p["groups"]["office"]["cost"][b] for p in parts),
                                   whole["groups"]["office"]["cost"][b], places=12, msg=b)

    def test_cli_window_and_label(self):
        with tempfile.TemporaryDirectory() as d:
            r = run_report(d, "--since", "2026-12-02", "--until", "2026-12-02")
            self.assertEqual(calls(r), 7)
            self.assertEqual(r["days"], 1)
            self.assertEqual(r["window"], {"since": "2026-12-02T00:00:00+00:00", "until": "2026-12-03T00:00:00+00:00",
                                           "label": "2026-12-02"})
            self.assertEqual(run_report(d, "--since", "2026-12-02", "--until", "2026-12-03")["window"]["label"],
                             "2026-12-02 to 2026-12-03")
            self.assertEqual(run_report(d, "--days", "2", "--until", "2026-12-02")["window"]["label"],
                             "2 days to 2026-12-02")
            self.assertEqual(run_report(d, "--since", "2026-12-03")["window"]["label"], "Since 2026-12-03")

    def test_cli_errors(self):
        for args in (["--since", "2026-12-02", "--days", "3"], ["--since", "2026-12-03", "--until", "2026-12-02"],
                     ["--since", "soon"]):
            with self.assertRaises(SystemExit, msg=args) as cm, redirect_stderr(io.StringIO()):
                cli.main(["report", "--out", "", *args])
            self.assertEqual(cm.exception.code, 2)

    def test_html_shows_window(self):
        r = json.loads(json.dumps(attribute.build_report(
            home=FIXTURE_HOME, agents={}, now=NOW, since=datetime(2026, 12, 1, tzinfo=timezone.utc),
            label="2026-12-01 to <now>"), default=list))
        self.assertIn("<div class=sub>2026-12-01 to &lt;now&gt; · ", report_html.render_html(r))


def fake_report(cost, findings=None, label=None, calls_=10):
    tokens = {b: v * 1000 for b, v in cost.items()}
    r = {"generated": "2026-12-05T00:00:00+00:00", "days": 7, "quality": {},
         "groups": {"office": {"cost": dict(cost), "tokens": tokens, "calls": calls_}}, "pairs": {}}
    if findings is not None:
        r["findings"] = findings
    if label:
        r["window"] = {"since": None, "until": None, "label": label}
    return r


def costs(**kw):
    c = dict.fromkeys(attribute.BUCKETS, 0.0)
    c.update(kw)
    return c


class Compare(unittest.TestCase):
    def setUp(self):
        self.a = fake_report(costs(work=60, coordination=30, stall=10),
                             [{"rule": "stall_clusters", "cost": 10, "text": "Worker Bot polled"},
                              {"rule": "top_senders", "cost": 5, "text": "Lead caused $5"}], label="week 1")
        self.b = fake_report(costs(work=100, coordination=50), [
            {"rule": "top_senders", "cost": 8, "text": "Lead caused $8"},
            {"rule": "carry_exceeds_direct", "cost": 3, "text": "carry > direct"}], calls_=20)

    def test_numbers(self):
        c = compare.compare(self.a, self.b)
        self.assertAlmostEqual(c["cost_change_pct"], 50.0)
        by = {x["bucket"]: x for x in c["buckets"]}
        self.assertAlmostEqual(by["work"]["share_a"], 60.0)
        self.assertAlmostEqual(by["work"]["share_b"], 100 / 1.5)
        self.assertAlmostEqual(by["stall"]["share_change_pts"], -10.0)
        self.assertAlmostEqual(sum(x["share_change_pts"] for x in c["buckets"]), 0.0)
        self.assertEqual(c["a"]["period"], "week 1")
        self.assertEqual(c["b"]["period"], "7 days to 2026-12-05")

    def test_findings_diff(self):
        f = compare.compare(self.a, self.b)["findings"]
        self.assertEqual([x["rule"] for x in f["appeared"]], ["carry_exceeds_direct"])
        self.assertEqual([x["rule"] for x in f["disappeared"]], ["stall_clusters"])
        self.assertEqual(f["still_present"], [{"rule": "top_senders", "subject": None, "text": "Lead caused $8",
                                                "cost_a": 5, "cost_b": 8}])

    def test_findings_from_engine_or_missing(self):
        a, b = fake_report(costs(work=1)), fake_report(costs(work=2))
        self.assertIsNone(compare.compare(a, b)["findings"])
        engine = lambda r: [{"rule": "x", "text": "big"}] if r is b else []  # noqa: E731
        self.assertEqual(compare.compare(a, b, engine)["findings"]["appeared"], [{"rule": "x", "text": "big"}])
        self.assertIn("Findings: not available", compare.to_text(compare.compare(a, b)))

    def test_different_subject_is_a_different_finding(self):
        def top(sender, cost):
            return {"rule": "top_senders", "cost": cost, "text": f"Messages from {sender}",
                    "evidence": {"senders": [{"sender": sender, "cost": cost}]}}
        heavy = {"rule": "coordination_heavy_agents", "cost": 9, "text": "Z heavy",
                 "evidence": {"agents": [{"agent": "agent:Z | R"}]}}
        a = fake_report(costs(work=1), [top("X", 383), heavy])
        b = fake_report(costs(work=1), [top("Y", 50), heavy])
        f = compare.compare(a, b)["findings"]
        self.assertEqual([x["text"] for x in f["appeared"]], ["Messages from Y"])
        self.assertEqual([x["text"] for x in f["disappeared"]], ["Messages from X"])
        self.assertEqual([(x["rule"], x["subject"]) for x in f["still_present"]],
                         [("coordination_heavy_agents", "agent:Z | R")])

    def test_cli_engine_uses_every_rule(self):
        from tokensplit import findings as engine
        seen = []
        with mock.patch.object(engine, "findings", lambda r, top=5: seen.append(top) or []):
            fn = cli._findings_fn()
            fn({})
        self.assertEqual(seen, [len(engine.RULES)])

    def test_empty_window(self):
        utc = timezone.utc
        empty = attribute.build_report(home=FIXTURE_HOME, agents={}, now=NOW,
                                       since=datetime(2026, 10, 1, tzinfo=utc), until=datetime(2026, 10, 31, tzinfo=utc))
        empty = json.loads(json.dumps(empty, default=list))
        self.assertEqual(empty["quality"].get("calls", 0), 0)
        self.assertEqual(empty["groups"]["office"], {"tokens": dict.fromkeys(attribute.BUCKETS, 0.0),
                                                     "cost": dict.fromkeys(attribute.BUCKETS, 0.0), "calls": 0})
        full = json.loads(json.dumps(attribute.build_report(home=FIXTURE_HOME, agents={}, now=NOW), default=list))
        from tokensplit.findings import RULES, findings
        engine = lambda r: findings(r, top=len(RULES))  # noqa: E731
        for a, b in ((empty, full), (full, empty), (empty, empty)):
            text = compare.to_text(compare.compare(a, b, engine))
            self.assertIn("Total spend", text)
        self.assertIn("(n/a)", compare.to_text(compare.compare(empty, full, engine)))
        # render: an empty office still renders (no findings, quality n/a)
        self.assertIn("0 model calls", report_html.render_html(empty))

    def test_zero_total(self):
        c = compare.compare(fake_report(costs()), fake_report(costs(work=5)))
        self.assertIsNone(c["cost_change_pct"])
        self.assertIn("(n/a)", compare.to_text(c))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            pa, pb, pj = (os.path.join(d, n) for n in ("a.json", "b.json", "c.json"))
            for p, r in ((pa, self.a), (pb, self.b)):
                with open(p, "w") as fh:
                    json.dump(r, fh)
            with redirect_stdout(io.StringIO()) as out, mock.patch.object(cli, "_findings_fn", lambda: None):
                cli.main(["compare", pa, pb, "--json", pj])
            text = out.getvalue()
            with open(pj) as fh:
                self.assertEqual(json.load(fh)["cost_change_pct"], 50.0)
        self.assertIn("Total spend  $100.00 -> $150.00 (+50.0%)", text)
        self.assertIn("Stall               10.0%     0.0%   -10.0 pts", text)
        self.assertIn("  + carry > direct", text)
        self.assertIn("  - Worker Bot polled", text)
        self.assertIn("  = Lead caused $8 ($5.00 -> $8.00)", text)

    def test_cli_missing_file(self):
        with self.assertRaises(SystemExit) as cm, redirect_stderr(io.StringIO()):
            cli.main(["compare", "/nonexistent/a.json", "/nonexistent/b.json"])
        self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
