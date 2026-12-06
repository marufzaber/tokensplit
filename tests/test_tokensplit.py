# SPDX-License-Identifier: Apache-2.0
"""Tests for the tokensplit package. Standard library only; also runs under pytest.

    python3 -m unittest discover -s tests      (or: pytest)

tests/fixtures/home is a synthetic fake HOME built by tests/make_fixture.py.
tests/fixtures/expected_report.json is what the original prototype (profile.py on main before #2)
produced for it, so the package must reproduce it exactly.
"""
import io, json, os, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from tokensplit import attribute, cli, pricing, report_html, sources  # noqa: E402
from tokensplit.classify import classify_prompt, classify_tool  # noqa: E402

FIXTURE_HOME = os.path.join(HERE, "fixtures", "home")
EXPECTED = os.path.join(HERE, "fixtures", "expected_report.json")
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
WORKER = os.path.join(FIXTURE_HOME, ".isomux/provider-homes/p1/claude/projects/-home-x/s-worker.jsonl")


def assert_close(tc, a, b, path="$"):
    """Deep equality, with floats compared to 1e-9 relative (file order can change summation order)."""
    if isinstance(a, float) or isinstance(b, float):
        tc.assertAlmostEqual(a, b, delta=1e-9 * max(1.0, abs(a), abs(b)), msg=path)
    elif isinstance(a, dict):
        tc.assertEqual(sorted(a), sorted(b), path)
        for k in a:
            assert_close(tc, a[k], b[k], f"{path}.{k}")
    else:
        tc.assertEqual(a, b, path)


def fixture_report(days=14):
    r = attribute.build_report(days=days, home=FIXTURE_HOME, agents={}, now=NOW)
    return json.loads(json.dumps(r, default=list))


class MatchesPrototype(unittest.TestCase):
    def test_report_matches_prototype_output(self):
        with open(EXPECTED) as fh:
            expected = json.load(fh)
        report = fixture_report()
        # Fields added after the prototype (#5, #4, #6): everything the prototype wrote must still match.
        report.pop("stall_clusters")
        report.pop("prices")  # the price basis block (#6)
        report.pop("side_costs")  # tool side costs from Claude Code's records (#3)
        for k in ("sessions_housekeeping", "unpriced_models"):
            report["quality"].pop(k)
        # #8 measures carry in tokens: it moves tokens between work, coordination (mixed calls) and
        # carry, but not in or out of them, so compare those three as one sum.
        for r in (report, expected):
            for g in r["groups"].values():
                for part in (g["tokens"], g["cost"]):
                    part["work"] += part.pop("coordination_carry") + part.pop("coordination")
        assert_close(self, report, expected)

    def test_new_report_fields(self):
        r = fixture_report()
        self.assertEqual(r["quality"]["sessions_housekeeping"], 1)
        self.assertEqual(r["quality"]["unpriced_models"], {"claude-unknown-9": 1})
        self.assertEqual(r["stall_clusters"], [{"agent": "Worker | ?", "what": "Bash: gh", "count": 1,
                                                "cost": r["stall_clusters"][0]["cost"]}])
        self.assertAlmostEqual(r["stall_clusters"][0]["cost"], r["groups"]["office"]["cost"]["stall"])

    def test_every_bucket_is_exercised(self):
        cost = fixture_report()["groups"]["office"]["cost"]
        for b in attribute.BUCKETS:
            self.assertGreater(cost[b], 0, b)

    def test_quality_counts(self):
        self.assertEqual(fixture_report()["quality"],
                         {"sessions_total": 5, "sessions_unmapped": 2, "calls": 23, "calls_unpriced": 1,
                          "sessions_housekeeping": 1, "unpriced_models": {"claude-unknown-9": 1}})

    def test_window_excludes_old_calls(self):
        # the worker's first call is on 2026-11-01, outside a 14-day window but inside 60 days
        self.assertEqual(fixture_report(60)["quality"]["calls"], 24)
        self.assertEqual(fixture_report(14)["quality"]["calls"], 23)


class Labels(unittest.TestCase):
    def test_worker_session_labels(self):
        since = int(NOW.timestamp() * 1000) - 14 * 86400000
        labels = [r["label"] for r in attribute.parse_session(WORKER, since)]
        self.assertEqual(labels, [
            "work", "waste", "work", "stall", "work", "waste", "work", "work",   # member turn
            "coordination", "mixed", "coordination", "work", "work",             # agent turn
            "monitoring", "monitoring",                                          # self reminder
            "monitoring",                                                        # system wake-up
            "work",                                                              # mcp tool
        ])

    def test_split_sums_to_call_cost(self):
        since = int(NOW.timestamp() * 1000) - 14 * 86400000
        for r in attribute.parse_session(WORKER, since):
            if r["priced"]:
                usage_total = 10 + 20000 + 500 + 200
                self.assertAlmostEqual(sum(r["tokens"].values()), usage_total, places=6)

    def test_classify_prompt(self):
        self.assertEqual(classify_prompt("[Owner] hi"), ("member", None))
        self.assertEqual(classify_prompt('"Lead" (agent id: agent-ab1) from Room "R" x'), ("agent", "agent-ab1"))
        self.assertEqual(classify_prompt("[Scheduled message from your own past self] x"), ("self_reminder", None))
        self.assertEqual(classify_prompt("[Isomux] x"), ("system", None))
        self.assertEqual(classify_prompt("[automatic handoff] x"), ("handoff", None))
        self.assertEqual(classify_prompt("hello"), ("other", None))

    def test_classify_tool(self):
        bash = lambda c: classify_tool({"name": "Bash", "input": {"command": c}})  # noqa: E731
        self.assertEqual(bash("pytest -q"), "work")
        self.assertEqual(bash("curl localhost:4000/api/tasks"), "coordination")
        self.assertEqual(bash("curl localhost:4000/api/tasks && git push"), "mixed")
        self.assertEqual(bash("curl localhost:4000/api/agents/a1/preview-url"), "work")
        self.assertEqual(bash("curl localhost:4000/api/agents/a1/context"), "monitoring")
        self.assertEqual(classify_tool({"name": "SendMessage"}), "coordination")
        self.assertEqual(classify_tool({"name": "mcp__x__y"}), "work")
        self.assertEqual(classify_tool({"name": "ToolSearch"}), "neutral")


class Pricing(unittest.TestCase):
    def test_cost(self):
        u = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000,
             "cache_creation_input_tokens": 2_000_000,
             "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000}}
        self.assertAlmostEqual(pricing.cost("claude-opus-5-5", u), 4 + 20 + 0.2 + 5 + 8)

    def test_prefix_and_unknown(self):
        u = {"output_tokens": 1_000_000}
        self.assertAlmostEqual(pricing.cost("claude-opus-5-5-20261201", u), 20)
        self.assertIsNone(pricing.cost("gpt-x", u))
        self.assertIsNone(pricing.price_by_prefix(None))


class Sources(unittest.TestCase):
    def test_session_map(self):
        agents = {}
        m = sources.session_map(agents, sources.isomux_logs(FIXTURE_HOME))
        self.assertEqual(m, {"s-worker": "agent-worker", "other": "agent-lead", "s-lead": "agent-lead"})
        self.assertEqual(agents["agent-worker"], {"name": "Worker", "room": "?"})
        self.assertEqual(agents["agent-lead"]["name"], "Lead")

    def test_known_agents_are_kept(self):
        agents = {"agent-lead": {"name": "Boss", "room": "HQ"}}
        sources.session_map(agents, sources.isomux_logs(FIXTURE_HOME))
        self.assertEqual(agents["agent-lead"], {"name": "Boss", "room": "HQ"})


class Cli(unittest.TestCase):
    def test_report_writes_json(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"HOME": FIXTURE_HOME}), \
                mock.patch.object(attribute, "load_agents", lambda token: {}), \
                redirect_stdout(io.StringIO()):
            out = os.path.join(d, "r.json")
            cli.main(["report", "--scope", "all", "--days", "3650", "--json", out, "--out", "", "--no-config"])
            with open(out) as fh:
                r = json.load(fh)
        self.assertEqual(r["days"], 3650)
        self.assertEqual(r["quality"]["calls"], 24)

    def test_render_matches_report_html(self):
        report = fixture_report()
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()):
            src, dst = os.path.join(d, "r.json"), os.path.join(d, "r.html")
            with open(src, "w") as fh:
                json.dump(report, fh)
            cli.main(["render", src, dst])
            with open(dst) as fh:
                doc = fh.read()
        self.assertEqual(doc, report_html.render_html(report))
        self.assertIn("Where your office's tokens went", doc)

    def test_failed_render_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            dst = os.path.join(d, "r.html")
            broken = fixture_report()
            del broken["groups"]["office"]
            with self.assertRaises(KeyError):
                report_html.write_html(broken, dst)
            self.assertFalse(os.path.exists(dst))

    def test_render_wrapper_script(self):
        report = fixture_report()
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "r.json"), os.path.join(d, "r.html")
            with open(src, "w") as fh:
                json.dump(report, fh)
            p = subprocess.run([sys.executable, "-I", os.path.join(REPO, "render.py"), src, dst],
                               capture_output=True, text=True, cwd=d)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(os.path.getsize(dst) > 0)


if __name__ == "__main__":
    unittest.main()
