# SPDX-License-Identifier: Apache-2.0
"""Tests for tokensplit.findings. Synthetic data only. Runs under pytest or `python3 -m unittest`."""
import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tokensplit.findings import findings  # noqa: E402

BUCKETS = ["work", "coordination", "coordination_carry", "base_overhead", "waste", "stall", "monitoring"]


def group(**cost):
    c = dict.fromkeys(BUCKETS, 0.0)
    c.update(cost)
    return {"cost": c, "tokens": {b: v * 1000 for b, v in c.items()}, "calls": 10}


def make_report():
    agents = {
        "agent:Lead | Alpha": group(work=20, coordination=60, coordination_carry=20),       # 100, coord 80%
        "agent:Builder | Alpha": group(work=150, coordination=10, coordination_carry=30, stall=10),  # 200
        "agent:Tester | Beta": group(work=80, coordination=5, coordination_carry=5, stall=10),      # 100
        "agent:Tiny | Beta": group(coordination=1),                                         # below threshold
        "agent:Isomux chat summaries | Isomux housekeeping": group(monitoring=50),
        "agent:Unmapped (scripts, schedules, deleted agents) | ?": group(coordination=40),
    }
    office = dict.fromkeys(BUCKETS, 0.0)
    for g in agents.values():
        for b, v in g["cost"].items():
            office[b] += v
    groups = {"office": {"cost": office, "tokens": {}, "calls": 60}}
    groups.update(agents)
    return {
        "days": 14, "quality": {},
        "groups": groups,
        "pairs": {
            "Lead -> Builder": {"cost": 120.0, "tokens": 1},
            "Lead -> Tester": {"cost": 40.0, "tokens": 1},
            "Tester -> Builder": {"cost": 30.0, "tokens": 1},
        },
    }


def by_rule(fs):
    return {f["rule"]: f for f in fs}


class FindingsTest(unittest.TestCase):
    def setUp(self):
        self.r = make_report()
        self.office = sum(self.r["groups"]["office"]["cost"].values())  # 551

    def test_shape_and_ranking(self):
        fs = findings(self.r)
        self.assertTrue(3 <= len(fs) <= 5)
        costs = [f["cost"] for f in fs]
        self.assertEqual(costs, sorted(costs, reverse=True))
        for f in fs:
            self.assertEqual(set(f), {"rule", "cost", "text", "evidence"})
            self.assertTrue(f["text"].endswith("."))
            self.assertLessEqual(f["text"].count(". "), 1, f["text"])  # 1-2 sentences
            json.dumps(f)  # serializable

    def test_top_limits(self):
        self.assertEqual(len(findings(self.r, top=3)), 3)

    def test_agent_triggered_share(self):
        f = by_rule(findings(self.r))["agent_triggered_share"]
        self.assertAlmostEqual(f["cost"], 190.0)
        self.assertIn(f"{100 * 190 / self.office:.0f}%", f["text"])

    def test_coordination_heavy(self):
        f = by_rule(findings(self.r))["coordination_heavy_agents"]
        names = [a["agent"] for a in f["evidence"]["agents"]]
        self.assertEqual(names[0], "Lead | Alpha")
        self.assertIn("Lead (Alpha) spent 80%", f["text"])
        self.assertIn("highest among agents with at least 2% of spend (office average ", f["text"])
        self.assertNotIn("Tiny | Beta", names)           # below min spend share
        self.assertFalse(any(n.startswith("Unmapped") for n in names))  # placeholder excluded

    def test_coordination_heavy_names_the_next_agents_after_the_average(self):
        # #25: the other heavy agents follow in their own sentence, not "; next are ..."
        self.r["groups"]["agent:Tester | Beta"] = group(work=20, coordination=60, coordination_carry=10)
        f = by_rule(findings(self.r))["coordination_heavy_agents"]
        self.assertRegex(f["text"], r"of spend \(office average \d+%\)\. Next highest: Tester \(Beta\) 78%\.$")
        self.assertNotIn("next are", f["text"])

    def test_top_senders(self):
        f = by_rule(findings(self.r))["top_senders"]
        self.assertAlmostEqual(f["cost"], 160.0)
        self.assertIn("Messages from Lead started $160 of spend in the agents it messaged", f["text"])
        self.assertIn("most of it in Builder ($120)", f["text"])
        # the other senders are named as senders, not as more receivers (#25)
        self.assertIn("most of it in Builder ($120). Next biggest senders: ", f["text"])
        self.assertIn("Tester ($30)", f["text"])
        self.assertNotIn("next are", f["text"])

    def test_stall_fallback_without_clusters(self):
        f = by_rule(findings(self.r))["stall_clusters"]
        self.assertEqual(f["cost"], 10.0)
        self.assertIn("no stall_clusters", f["evidence"]["source"])
        # tie on stall cost broken by name: Builder before Tester
        self.assertTrue(f["text"].startswith("Builder (Alpha) spent $10 "))

    def test_stall_clusters(self):
        self.r["stall_clusters"] = [
            {"agent": "Builder | Alpha", "what": "Bash: gh", "count": 14, "cost": 53.0},
            {"agent": "Tester | Beta", "what": "Monitor", "count": 3, "cost": 4.0},
        ]
        f = by_rule(findings(self.r))["stall_clusters"]
        self.assertEqual(f["cost"], 53.0)
        self.assertIn("repeated the same `Bash: gh` call 14 times", f["text"])
        self.assertIn("All 2 stall clusters cost $57", f["text"])

    def test_stall_cluster_never_shows_command_text(self):
        secret = 'curl -H "Authorization: Bearer sk-SECRET" localhost:4000/api/x'
        self.r["stall_clusters"] = [{"agent": "Builder | Alpha", "what": secret, "command": secret,
                                     "count": 2, "cost": 5.0}]
        f = by_rule(findings(self.r))["stall_clusters"]
        self.assertIn("repeated the same call 2 times", f["text"])
        self.assertNotIn("SECRET", json.dumps(findings(self.r)))

    def test_carry_exceeds_direct(self):
        f = by_rule(findings(self.r))["carry_exceeds_direct"]
        self.assertEqual(f["evidence"]["agents"][0]["agent"], "Builder | Alpha")
        self.assertIn("paid $30 to re-read", f["text"])
        self.assertEqual(f["evidence"]["agent_count"], 1)  # Lead: carry 20 < direct 60; Tester: equal

    def test_no_hard_coded_names(self):
        """Renaming every agent changes the text, never breaks the rules."""
        r = copy.deepcopy(self.r)
        ren = {"Lead": "Zed", "Builder": "Yan", "Tester": "Xo"}
        r["groups"] = {next((k.replace(o, n) for o, n in ren.items() if o in k), k): v
                       for k, v in r["groups"].items()}
        r["pairs"] = {" -> ".join(ren[p] for p in k.split(" -> ")): v for k, v in r["pairs"].items()}
        fs = findings(r)
        self.assertEqual([f["rule"] for f in fs], [f["rule"] for f in findings(self.r)])
        text = " ".join(f["text"] for f in fs)
        self.assertIn("Zed", text)
        self.assertNotIn("Lead", text)

    def test_empty_and_minimal_reports(self):
        self.assertEqual(findings({}), [])
        self.assertEqual(findings({"groups": {}}), [])
        self.assertEqual(findings({"groups": {"office": group()}, "pairs": {}}), [])
        # one agent doing only work: nothing to report
        r = {"groups": {"office": group(work=5), "agent:Solo | R": group(work=5)}, "pairs": {}}
        self.assertEqual(findings(r), [])

    def test_self_messages_ignored(self):
        self.r["pairs"] = {"Builder -> Builder": {"cost": 500.0, "tokens": 1},
                           "Lead -> Builder": {"cost": 20.0, "tokens": 1}}
        rules = by_rule(findings(self.r))
        self.assertEqual(rules["agent_triggered_share"]["cost"], 20.0)
        self.assertEqual(rules["top_senders"]["evidence"]["senders"][0]["sender"], "Lead")

    def test_sub_cent_findings_skipped(self):
        r = {"groups": {"office": group(work=1, coordination_carry=0.003),
                        "agent:A | R": group(work=1, coordination_carry=0.003)}, "pairs": {}}
        self.assertEqual(findings(r), [])

    def test_money_format(self):
        from tokensplit.findings import money
        self.assertEqual([money(x) for x in (0, 0.004, 0.5, 12.4, 1234.5)],
                         ["$0.00", "<$0.01", "$0.50", "$12", "$1,234"])

    def test_no_pairs_no_agent_rules(self):
        self.r["pairs"] = {}
        rules = by_rule(findings(self.r))
        self.assertNotIn("agent_triggered_share", rules)
        self.assertNotIn("top_senders", rules)

    def test_cli(self):
        import contextlib, io
        from tokensplit.findings import main
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.json")
            with open(p, "w") as fh:
                json.dump(self.r, fh)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(main([p]), 0)
            self.assertEqual(len(json.loads(buf.getvalue())), 5)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main([]), 2)

if __name__ == "__main__":
    unittest.main()
