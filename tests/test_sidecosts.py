# SPDX-License-Identifier: Apache-2.0
"""Tool side costs from Claude Code's cost records (#3)."""
import pytest

from tokensplit.sidecosts import Session, last_cost_state, summarize

OPUS, HAIKU = "claude-opus-5-5", "claude-haiku-5-5"


def session(visible=1.0, in_window=1.0, cr=1000, state_cr=1000, total=1.5, searches=10, extra=None):
    s = Session()
    s.add_call(OPUS, {"cache_read_input_tokens": cr}, visible - in_window, False)
    s.add_call(OPUS, {"cache_read_input_tokens": 0}, in_window, True)
    mu = {OPUS: {"cacheReadInputTokens": state_cr, "webSearchRequests": searches}}
    mu.update(extra or {})
    s.state = {"type": "cost-state", "totalCostUSD": total, "modelUsage": mu}
    return s


def test_side_cost_and_web_search_split():
    assert session().side(10) == pytest.approx((0.5, 0.1))


def test_spread_over_the_window_by_visible_cost():
    assert session(visible=1.0, in_window=0.25).side(10) == pytest.approx((0.125, 0.025))


def test_helper_models_only_in_the_record_are_fine():
    s = session(extra={HAIKU: {"cacheReadInputTokens": 0, "webSearchRequests": 5}})
    assert s.side(10) == pytest.approx((0.5, 0.15))


def test_incomplete_or_missing_record_is_unverified():
    assert session(state_cr=500).side(10) is None
    s = session(); s.state = None
    assert s.side(10) is None
    assert session(state_cr=1009).side(10) is not None   # within 1%


def test_record_below_the_transcript_gives_zero_not_negative():
    assert session(total=0.9).side(10) == (0.0, 0.0)


def test_web_search_never_exceeds_the_side_cost():
    assert session(total=1.05, searches=100).side(10) == pytest.approx((0.05, 0.05))


def test_synthetic_calls_do_not_need_coverage():
    s = session()
    s.add_call("<synthetic>", {"cache_read_input_tokens": 5}, 0.0, True)
    assert s.side(10) is not None


def test_summarize_counts_only_sessions_in_the_window():
    out_of_window = session(in_window=0.0)
    out = summarize({"a": session(), "b": session(state_cr=1), "c": out_of_window}, 10)
    assert out == pytest.approx({"cost": 0.5, "web_search": 0.1, "helper_calls": 0.4, "sessions": 1,
                                 "sessions_unverified": 1})


def test_last_cost_state():
    assert last_cost_state([{"type": "cost-state", "totalCostUSD": 1}, {"type": "user"},
                            {"type": "cost-state", "totalCostUSD": 2}])["totalCostUSD"] == 2
    assert last_cost_state([{"type": "user"}]) is None


def test_report_text_shows_side_costs_outside_the_percentages():
    from tokensplit.report_html import side_note, side_sub
    from tokensplit.summary import summary_lines
    r = {"side_costs": {"cost": 250.0, "web_search": 100.0, "helper_calls": 150.0, "sessions": 9,
                        "sessions_unverified": 2}}
    assert side_sub(r, 1000.0) == ("≈$1,250 total, of which ≈$250 tool side costs (web search fees and helper "
                                   "calls, priced by Claude Code; not in the percentages)")
    assert side_sub({}, 1000.0) == "≈$1,000 at list API prices"
    small = {"side_costs": {"cost": 0.5}}
    assert side_sub(small, 0.53).startswith("≈$1.03 total, of which ≈$0.50 tool side costs")
    assert side_sub({}, 12.345) == "≈$12.35 at list API prices"
    note = side_note(r)
    assert "9 sessions did, 2 had no complete record" in note and "≈$100.00" in note
    assert side_note({}) == ""
    office = {"calls": 3, "tokens": {"work": 1e6}, "cost": dict.fromkeys(
        ["work", "coordination", "coordination_carry", "base_overhead", "waste", "stall", "monitoring"], 0.0)}
    office["cost"]["work"] = 1000.0
    rep = {"days": 7, "generated": "2026-12-06T00:00:00+00:00", "groups": {"office": office}, "pairs": {}}
    first = summary_lines(dict(rep, side_costs=r["side_costs"]))[0]
    assert "$1,250 total at list API prices, of which $250 tool side costs" in first
    assert "$1,000 at list API prices," in summary_lines(rep)[0]
