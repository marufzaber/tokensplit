# SPDX-License-Identifier: Apache-2.0
"""`tokensplit demo` (#21): a synthetic report that looks like a real one, with no office and no traces."""
import io, json, os, sys, time
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest import mock

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tokensplit import attribute, cli, demo, findings, quality, report_html, sources, summary  # noqa: E402

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def report():
    return json.loads(json.dumps(demo.build_demo_report(now=NOW), default=list))


def test_every_bucket_and_all_finding_rules(report):
    off = report["groups"]["office"]
    for b in attribute.BUCKETS:
        assert off["cost"][b] > 0, b
    rules = {f["rule"] for f in findings.findings(report, top=len(findings.RULES))}
    assert rules == {"agent_triggered_share", "top_senders", "coordination_heavy_agents", "carry_exceeds_direct",
                     "stall_clusters"}


def test_who_causes_whom_and_quality_box(report):
    assert {"Planner -> Worker 1", "Planner -> Worker 2", "Planner -> Worker 3", "Planner -> Reviewer"} <= set(report["pairs"])
    dq = quality.data_quality(report)
    assert 90 <= dq["score_pct"] < 100                       # one realistic gap: an unpriced preview model
    assert not {i["key"]: i for i in dq["items"]}["unpriced"]["ok"]


def test_only_made_up_names(report):
    names = {k.split(":", 1)[1].split(" | ")[0] for k in report["groups"] if k.startswith("agent:")}
    assert names == set(demo.AGENTS.values())
    assert {k for k in report["groups"] if k.startswith("room:")} == {"room:" + demo.ROOM}


def test_clearly_marked_as_demo(report):
    assert report["window"]["label"] == demo.LABEL
    doc = report_html.render_html(report)
    assert "Demo: a synthetic week of made-up agents (not your office)" in doc
    assert summary.summary_lines(report)[0].startswith("Demo: ")


def test_deterministic_for_the_same_time():
    a = demo.build_demo_report(now=NOW)
    b = demo.build_demo_report(now=NOW)
    assert json.dumps(a, default=list, sort_keys=True) == json.dumps(b, default=list, sort_keys=True)


def test_needs_no_office_no_home_and_is_quick(tmp_path):
    boom = mock.Mock(side_effect=AssertionError("office API used"))
    t0 = time.time()
    with mock.patch.object(attribute, "load_agents", boom), \
            mock.patch.object(sources.urllib.request, "urlopen", boom), \
            mock.patch.dict(os.environ, {"HOME": str(tmp_path / "nowhere")}):
        r = demo.build_demo_report()
    assert r["groups"]["office"]["calls"] > 300
    assert time.time() - t0 < 10
    assert not (tmp_path / "nowhere").exists()


def test_cli(tmp_path):
    out, js = tmp_path / "demo.html", tmp_path / "demo.json"
    with redirect_stdout(io.StringIO()) as text:
        cli.main(["demo", "--out", str(out), "--json", str(js)])
    assert "synthetic demo" in text.getvalue()
    assert "Where your office's tokens went" in out.read_text()
    with redirect_stdout(io.StringIO()) as s:
        cli.main(["summary", str(js)])
    assert len(s.getvalue().splitlines()) == 5


def test_side_costs_like_a_real_report(report):
    """Every demo session ends with a complete Claude Code cost record, so the side-cost line shows."""
    sc = report["side_costs"]
    assert sc["sessions"] == len(demo.AGENTS) and sc["sessions_unverified"] == 0
    assert sc["web_search"] > 0 and sc["helper_calls"] > 0
    assert "tool side costs" in report_html.render_html(report)
    assert "tool side costs" in summary.summary_lines(report)[0]
