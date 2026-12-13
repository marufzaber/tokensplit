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
    assert "9 sessions did, 2 had no matching record" in note and "≈$100.00" in note
    assert side_note({}) == ""
    office = {"calls": 3, "tokens": {"work": 1e6}, "cost": dict.fromkeys(
        ["work", "coordination", "coordination_carry", "base_overhead", "waste", "stall", "monitoring"], 0.0)}
    office["cost"]["work"] = 1000.0
    rep = {"days": 7, "generated": "2026-12-06T00:00:00+00:00", "groups": {"office": office}, "pairs": {}}
    first = summary_lines(dict(rep, side_costs=r["side_costs"]))[0]
    assert "$1,250 total at list API prices, of which $250 tool side costs" in first
    assert "$1,000 at list API prices," in summary_lines(rep)[0]


# ---- #101: the latest record covers the calls written before it -------------------------------

import json, random  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

from tokensplit.attribute import parse_session  # noqa: E402
from tokensplit.demo import Session as Transcript  # noqa: E402
from tokensplit.pricing import BUILTIN, cost  # noqa: E402

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
HELPER = 0.10  # side cost in the record: helper calls with no message in the transcript


def record(*entry_lists, side=HELPER, restate=1):
    """A cost-state line for the assistant entries given (main before it, covered sub-agent calls)."""
    visible, cache = 0.0, {}
    for entries in entry_lists:
        for e in entries:
            if e["type"] == "assistant":
                m, u = e["message"]["model"], e["message"]["usage"]
                visible += cost(m, u, BUILTIN) or 0.0
                cache[m] = cache.get(m, 0) + u["cache_read_input_tokens"]
    return {"type": "cost-state", "totalCostUSD": restate * visible + side,
            "modelUsage": {m: {"cacheReadInputTokens": restate * c, "webSearchRequests": 0} for m, c in cache.items()}}


def transcript(start, n, model=OPUS, seed=1):
    t = Transcript(model, start, random.Random(seed))
    t.prompt("work", gap=0)
    for i in range(n):
        t.call([("Bash", {"command": f"pytest -k c{i}"}, f"{i} ok", False)], gap=1)
    for i, e in enumerate(x for x in t.entries if x["type"] == "assistant"):
        e["message"]["id"] = f"msg_{seed}_{i}"  # unique across transcripts (demo ids use id(), which is reused)
    return t


def write(path, entries):
    with open(path, "w") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")
    return str(path)


def ms(dt):
    return int(dt.timestamp() * 1000)


def totals(main, subs=(), since=0, until=None):
    s = Session()
    list(parse_session(main, since, False, None, until, s))
    for f in subs:
        part = Session()
        list(parse_session(f, since, True, None, until, part))
        s.merge(part)
    return s


def builtin(entries):
    return sum(cost(e["message"]["model"], e["message"]["usage"], BUILTIN) or 0.0
               for e in entries if e["type"] == "assistant")


def test_record_mid_file_covers_only_the_calls_before_it(tmp_path):
    before = transcript(T0, 4).entries
    after = transcript(T0 + timedelta(minutes=10), 3, seed=2).entries[1:]  # still running: calls after the record
    main = write(tmp_path / "s.jsonl", before + [record(before)] + after)
    s = totals(main)
    assert s.side(10) == pytest.approx((HELPER, 0.0))
    out = summarize({"s": s}, 10)
    assert out["sessions"] == 1 and out["sessions_unverified"] == 0


def test_lagging_record_spreads_only_over_covered_calls_in_the_window(tmp_path):
    before = transcript(T0, 4).entries
    after = transcript(T0 + timedelta(minutes=10), 3, seed=2).entries[1:]
    main = write(tmp_path / "s.jsonl", before + [record(before)] + after)
    calls = [e for e in before if e["type"] == "assistant"]
    since = calls[2]["timestamp"]  # the window starts at the third covered call
    s = totals(main, since=ms(datetime.fromisoformat(since.replace("Z", "+00:00"))))
    share = builtin(calls[2:]) / builtin(calls)  # calls after the record get no share
    assert s.side(10) == pytest.approx((HELPER * share, 0.0))


def test_record_covers_sub_agent_calls_before_it(tmp_path):
    main_t = transcript(T0, 1)
    main_t.call([("Task", {"description": "look", "prompt": "look"}, "", False)], gap=1)
    task_result = main_t.entries.pop()        # the Task result comes after the sub-agent's calls
    sub = transcript(T0 + timedelta(minutes=2), 3, model=HAIKU, seed=3).entries
    task_result["timestamp"] = (T0 + timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    late_sub = transcript(T0 + timedelta(minutes=20), 2, model=HAIKU, seed=4).entries  # after the record
    later = transcript(T0 + timedelta(minutes=20), 2, seed=5).entries[1:]
    head = main_t.entries + [task_result]
    main = write(tmp_path / "s.jsonl", head + [record(head, sub)] + later)
    (tmp_path / "s" / "subagents").mkdir(parents=True)
    subs = [write(tmp_path / "s" / "subagents" / "agent-a.jsonl", sub),
            write(tmp_path / "s" / "subagents" / "agent-b.jsonl", late_sub)]
    s = totals(main, subs)
    assert s.side(10) == pytest.approx((HELPER, 0.0))
    # a record that left the sub-agent's calls out would not match them: unverified
    main2 = write(tmp_path / "s2.jsonl", head + [record(head)] + later)
    assert totals(main2, subs[:1]).side(10) is None


def test_resumed_session_record_restating_earlier_cost_adds_nothing(tmp_path):
    before = transcript(T0, 4).entries
    main = write(tmp_path / "s.jsonl", before + [record(before, restate=2)])  # earlier cost counted again
    s = totals(main)
    assert s.side(10) is None
    out = summarize({"s": s}, 10)
    assert out["sessions_unverified"] == 1 and out["cost"] == 0.0


def test_record_at_the_end_is_unchanged(tmp_path):
    before = transcript(T0, 4).entries
    main = write(tmp_path / "s.jsonl", before + [record(before)])
    assert totals(main).side(10) == pytest.approx((HELPER, 0.0))


def test_report_reads_a_sessions_older_sub_agent_files_for_its_record(tmp_path):
    """A sub-agent file last written before the window is still read (#96): the main file's record counts
    its calls, so without them the session would be unverified. It adds no calls and no session count."""
    import os
    from tokensplit import claude_code
    proj = tmp_path / "projects" / "-work"
    (proj / "s" / "subagents").mkdir(parents=True)
    sub_entries = transcript(T0, 2, seed=3).entries
    sub = write(proj / "s" / "subagents" / "agent-a.jsonl", sub_entries)
    main_entries = transcript(T0 + timedelta(minutes=40), 3).entries
    write(proj / "s.jsonl", main_entries + [record(main_entries + sub_entries)])
    old = (T0 + timedelta(minutes=10)).timestamp()
    os.utime(sub, (old, old))
    since, until = T0 + timedelta(minutes=30), T0 + timedelta(hours=2)
    r = claude_code.build_report(claude_dir=str(tmp_path), since=since, until=until, now=until, jobs=1)
    sc = r["side_costs"]
    assert sc["sessions"] == 1 and sc["sessions_unverified"] == 0
    share = builtin(main_entries) / builtin(main_entries + sub_entries)  # the sub-agent's calls are before the window
    assert sc["cost"] == pytest.approx(HELPER * share)
    assert r["quality"]["sessions_total"] == 1
    assert r["groups"]["office"]["calls"] == sum(1 for e in main_entries if e["type"] == "assistant")
