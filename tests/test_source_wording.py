# SPDX-License-Identifier: Apache-2.0
"""#68: reports from plain Claude Code and from traces don't talk about an office or Isomux.
Isomux reports keep their wording. Synthetic data only."""
import json

from test_claude_code import claude_dir, report as cc_report  # noqa: F401  (pytest fixture)
from test_otel import Trace, doc
from tokensplit import otel
from tokensplit.demo import build_demo_report
from tokensplit.findings import rule_coordination_heavy
from tokensplit.quality import data_quality
from tokensplit.report_html import CLAUDE_CODE_METHOD, ISOMUX_METHOD, render_html


def otel_report(tmp_path):
    t = Trace("9" * 32)
    a = t.agent("agent-a", 0, 50)
    t.chat(1, a)
    t.tool("search", 3, a, gen_ai__transfer__mode="pass_control", gen_ai__transfer__target__name="agent-b")
    t.chat(52, t.agent("agent-b", 51, 60))
    p = tmp_path / "t.json"
    p.write_text(json.dumps(doc(t)))
    return json.loads(json.dumps(otel.build_report_otel([str(p)]), default=list))


def assert_no_office(r):
    page = render_html(r).lower()
    assert "isomux" not in page and "office" not in page
    assert "where your agents' tokens went" in page


def test_claude_code_report_has_no_office_or_isomux(claude_dir):  # noqa: F811
    r = cc_report(claude_dir)
    assert r["source"] == "claude_code"
    assert_no_office(r)
    assert "housekeeping" not in {i["key"] for i in data_quality(r)["items"]}


def test_trace_report_has_no_office_or_isomux(tmp_path):
    assert_no_office(otel_report(tmp_path))


def test_isomux_report_keeps_its_wording():
    r = json.loads(json.dumps(build_demo_report(), default=list))
    page = render_html(r)
    assert "Where your office's tokens went" in page and "Isomux logs" in page and "/isomux-usage" in page
    assert "Isomux before v2026.12.8: its /isomux-usage shows higher" in page  # fixed upstream (isomux#98)
    assert "housekeeping" in {i["key"] for i in data_quality(r)["items"]}


def test_coordination_heavy_finding_names_the_average_per_source():
    def group(work, coord):
        return {"cost": {"work": work, "coordination": coord, "coordination_carry": 0.0}}
    r = {"groups": {"office": group(80.0, 20.0), "agent:A | p": group(10.0, 40.0), "agent:B | p": group(70.0, 0.0)}}
    assert "(office average 20%)" in rule_coordination_heavy(r, 100.0)["text"]
    r["source"] = "claude_code"
    assert "(average for all agents 20%)" in rule_coordination_heavy(r, 100.0)["text"]


def test_claude_code_method_rewrites_every_isomux_line():
    # CLAUDE_CODE_METHOD is ISOMUX_METHOD with sentences replaced: a reworded sentence would silently stay
    assert CLAUDE_CODE_METHOD != ISOMUX_METHOD
    for isomux_only in ("Isomux", "member", "task board", "housekeeping"):
        assert isomux_only not in CLAUDE_CODE_METHOD, isomux_only
    assert "sub-agent or teammate" in CLAUDE_CODE_METHOD
