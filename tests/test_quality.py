# SPDX-License-Identifier: Apache-2.0
"""Tests for tokensplit.quality. Synthetic data only. Runs under pytest or `python3 -m unittest`."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tokensplit.quality import data_quality, html_box, main  # noqa: E402

BUCKETS = ["work", "coordination", "coordination_carry", "base_overhead", "waste", "stall", "monitoring"]


def group(total):
    c = dict.fromkeys(BUCKETS, 0.0)
    c["work"] = total
    return {"cost": c, "tokens": {}, "calls": 1}


def make_report(unmapped=0.0, unknown_room=0.0, unpriced=0, quality_extra=None):
    groups = {
        "agent:A | Room1": group(100.0),
        "agent:Isomux chat summaries | Isomux housekeeping": group(5.0),
    }
    if unmapped:
        groups["agent:Unmapped (scripts, schedules, deleted agents) | ?"] = group(unmapped)
    if unknown_room:
        groups["agent:Old worker | ? (killed)"] = group(unknown_room)
    groups["office"] = group(sum(_c(g) for g in groups.values()))
    q = {"sessions_total": 50, "sessions_unmapped": 12, "calls": 1000, "calls_unpriced": unpriced}
    q.update(quality_extra or {})
    return {"groups": groups, "quality": q}


def _c(g):
    return sum(g["cost"].values())


def items(dq):
    return {i["key"]: i for i in dq["items"]}


class QualityTest(unittest.TestCase):
    def test_clean_data_scores_100(self):
        dq = data_quality(make_report(quality_extra={"sessions_housekeeping": 12}))
        self.assertEqual(dq["score_pct"], 100)
        self.assertTrue(all(i["ok"] for i in dq["items"]))
        self.assertTrue(all(i["tip"] == "" for i in dq["items"]))
        self.assertEqual(items(dq)["unmapped"]["value"], "0 (0.0% of spend)")
        self.assertEqual(items(dq)["housekeeping"]["value"], "12")
        self.assertNotIn("unknown_room", items(dq))

    def test_score_combines_unmapped_spend_and_unpriced_calls(self):
        # 10 of 115 dollars unmapped, 50 of 1000 calls unpriced -> 0.913 * 0.95 = 86.7% -> 86
        dq = data_quality(make_report(unmapped=10.0, unpriced=50))
        self.assertEqual(dq["score_pct"], 86)
        it = items(dq)
        self.assertFalse(it["unmapped"]["ok"])
        self.assertIn("~/.isomux/logs", it["unmapped"]["tip"])
        self.assertFalse(it["unpriced"]["ok"])
        self.assertEqual(it["unpriced"]["value"], "50 of 1,000 (5.0%)")
        self.assertIn("tokensplit prices MODEL > my-prices.json", it["unpriced"]["tip"])
        self.assertIn("--prices my-prices.json", it["unpriced"]["tip"])

    def test_score_never_rounds_up_to_100(self):
        dq = data_quality(make_report(unpriced=1))  # 99.9%
        self.assertEqual(dq["score_pct"], 99)

    def test_housekeeping_subtracted_from_unmapped_when_counted(self):
        self.assertTrue(items(data_quality(make_report(quality_extra={"sessions_housekeeping": 10})))
                        ["unmapped"]["value"].startswith("2 "))
        it = items(data_quality(make_report()))
        self.assertIn("includes housekeeping", it["unmapped"]["value"])
        self.assertEqual(it["housekeeping"]["value"], "not counted")

    def test_unknown_room(self):
        it = items(data_quality(make_report(unknown_room=15.0)))["unknown_room"]
        self.assertFalse(it["ok"])
        self.assertEqual(it["value"], "12.5% of spend")
        self.assertIn("ISOMUX_AGENT_TOKEN", it["tip"])

    def test_unpriced_models_listed(self):
        dq = data_quality(make_report(unpriced=7, quality_extra={"unpriced_models": {"m-a": 2, "m-b": 5}}))
        self.assertTrue(items(dq)["unpriced"]["value"].endswith(": m-b, m-a"))

    def test_estimates_listed(self):
        keys = [e["key"] for e in data_quality(make_report())["estimates"]]
        self.assertEqual(keys, ["carry", "base_overhead", "cost", "split"])

    def test_cost_estimate_matches_the_side_costs_line(self):
        # #52: the header adds side costs when the report has them, so the box must not say "left out"
        def cost_text(r):
            return {e["key"]: e["text"] for e in data_quality(r)["estimates"]}["cost"]
        with_side = make_report()
        with_side["side_costs"] = {"cost": 0.6, "web_search": 0.1, "helper_calls": 0.5,
                                   "sessions": 3, "sessions_unverified": 1}
        self.assertIn("added as a separate line", cost_text(with_side))
        self.assertNotIn("left out", cost_text(with_side))
        self.assertIn("left out", cost_text(make_report()))  # older report.json with no side_costs block

    def test_all_calls_unpriced_scores_zero(self):
        r = {"groups": {"office": group(0.0), "agent:A | R": group(0.0)},
             "quality": {"sessions_total": 1, "sessions_unmapped": 0, "calls": 10, "calls_unpriced": 10}}
        dq = data_quality(r)
        self.assertEqual(dq["score_pct"], 0)
        self.assertIn("Data quality: 0%", html_box(dq))

    def test_empty_report(self):
        dq = data_quality({})
        self.assertIsNone(dq["score_pct"])
        self.assertFalse(items(dq)["sessions"]["ok"])
        self.assertIn("n/a", html_box(dq))

    def test_html_escapes_and_shows_score(self):
        dq = data_quality(make_report(unpriced=3, quality_extra={"unpriced_models": {"<script>": 3}}))
        h = html_box(dq)
        self.assertIn("Data quality: 99%", h)
        self.assertNotIn("<script>", h)
        self.assertIn("&lt;script&gt;", h)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.json")
            with open(p, "w") as fh:
                json.dump(make_report(), fh)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(main([p]), 0)
            self.assertEqual(json.loads(buf.getvalue())["score_pct"], 100)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main([]), 2)


if __name__ == "__main__":
    unittest.main()
