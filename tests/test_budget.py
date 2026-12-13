# SPDX-License-Identifier: Apache-2.0
"""Budgets and `tokensplit check` (#88). Synthetic reports and traces only."""
import io, json, os, sys, time
from contextlib import redirect_stderr, redirect_stdout

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from tokensplit import budget, cli, overrides  # noqa: E402

BUCKETS = ("work", "coordination", "coordination_carry", "base_overhead", "waste", "stall", "monitoring")


def g(work=0.0, coord=0.0, carry=0.0, other=0.0, calls=1, tokens=None):
    cost = dict.fromkeys(BUCKETS, 0.0)
    cost.update(work=work, coordination=coord, coordination_carry=carry, base_overhead=other)
    tok = {b: v * 1e6 for b, v in cost.items()} if tokens is None else tokens
    return {"cost": cost, "tokens": tok, "calls": calls}


def report(priced=True):
    """Office $60 in 24 h: Backend $45 (Planner $25, mostly coordination; Worker $20), Docs $15 (Writer)."""
    groups = {
        "office": g(work=30, coord=20, carry=5, other=5, calls=30),
        "room:Backend": g(work=18, coord=19, carry=4, other=4, calls=20),
        "room:Docs": g(work=12, coord=1, carry=1, other=1, calls=10),
        "agent:Planner | Backend": g(work=2, coord=18, carry=3, other=2, calls=10),
        "agent:Worker | Backend": g(work=16, coord=1, carry=1, other=2, calls=10),
        "agent:Writer | Docs": g(work=12, coord=1, carry=1, other=1, calls=10),
    }
    pairs = {"Worker -> Planner": {"cost": 9.0, "tokens": 9e6}, "Writer -> Planner": {"cost": 4.0, "tokens": 4e6},
             "Planner -> Worker": {"cost": 12.0, "tokens": 12e6}, "Planner -> other (3 agents)": {"cost": 50.0, "tokens": 5e7, "pairs": 3}}
    if not priced:
        for v in groups.values():
            v["cost"] = dict.fromkeys(BUCKETS, 0.0)
        for v in pairs.values():
            v["cost"] = 0.0
    return {"groups": groups, "pairs": pairs, "window": {"label": "Last 24 hours"}}


# --- parsing ------------------------------------------------------------------------------------------

def test_parse_full_section():
    limits = budget.parse({"day_usd": 50, "max_coordination": 0.3,
                           "room": {"Backend": {"day_usd": 20}},
                           "agent": {"Reviewer": {"day_usd": 5, "max_coordination": 0.5}}})
    assert limits == [("office", None, "day_usd", 50.0), ("office", None, "max_coordination", 0.3),
                      ("room", "Backend", "day_usd", 20.0),
                      ("agent", "Reviewer", "day_usd", 5.0), ("agent", "Reviewer", "max_coordination", 0.5)]
    assert budget.parse(None) == [] and budget.parse({}) == []


@pytest.mark.parametrize("section, says", [
    ([], "must be a table"),
    ({"day_usd": "50"}, "must be a number"),
    ({"day_usd": True}, "must be a number"),
    ({"day_usd": float("nan")}, "must be a number"),
    ({"day_usd": 0}, "more than 0"),
    ({"day_usd": -5}, "more than 0"),
    ({"max_coordination": 0}, "between 0 and 1"),
    ({"max_coordination": 30}, "between 0 and 1"),
    ({"daily_usd": 5}, "unknown key 'daily_usd'"),
    ({"room": ["Backend"]}, "must hold tables"),
    ({"room": {"Backend": 20}}, "must be a table"),
    ({"room": {"Backend": {}}}, "has no limit"),
    ({"agent": {" ": {"day_usd": 1}}}, "empty name"),
    ({"agent": {"A": {"max_coordination": 0.5, "usd": 1}}}, "unknown key 'usd'"),
])
def test_parse_bad_values(section, says):
    with pytest.raises(budget.BudgetError, match=says):
        budget.parse(section)


def test_overrides_accept_a_budget_section():
    assert len(overrides.parse({"budget": {"day_usd": 5}, "tools": {"x": "work"}})) == 1


# --- evaluating -------------------------------------------------------------------------------------------

def run(limits, rep=None, hours=24):
    results, warnings = budget.evaluate(rep or report(), budget.parse(limits), hours)
    return results, warnings


def test_office_ok_and_over():
    (spend, coord), _ = run({"day_usd": 70, "max_coordination": 0.45})
    assert (spend["status"], spend["value"]) == ("OK", 60.0) and spend["contributor"] is None
    assert coord["status"] == "OK" and coord["value"] == pytest.approx(25 / 60)
    assert budget.exit_code([spend, coord]) == 0
    (spend, coord), _ = run({"day_usd": 50, "max_coordination": 0.4})
    assert spend["status"] == "OVER" and spend["contributor"] == {"kind": "agent", "name": "Planner (Backend)", "value": 25.0,
                                                                  "agent": "Planner", "room": "Backend"}
    assert coord["status"] == "OVER" and coord["value"] == pytest.approx(25 / 60)
    assert coord["contributor"] == {"kind": "agent", "name": "Planner (Backend)", "value": 21.0,
                                    "agent": "Planner", "room": "Backend"}
    assert budget.exit_code([spend, coord]) == 2


def test_hours_scale_the_daily_limit():
    (spend,), _ = run({"day_usd": 100}, hours=12)  # limit $50 for 12 h
    assert spend["status"] == "OVER" and spend["limit_window"] == 50.0
    assert "limit $50.00 ($100/day)" in budget.line(spend, 12)


def test_room_and_agent_names_ignore_case():
    results, warnings = run({"room": {"backend": {"day_usd": 40}}, "agent": {"PLANNER": {"max_coordination": 0.5}}})
    room, agent = results
    assert room["status"] == "OVER" and room["value"] == 45.0
    assert room["contributor"]["name"] == "Planner (Backend)"
    assert agent["status"] == "OVER" and agent["value"] == pytest.approx(21 / 25) and not warnings
    # who started the agent's spend: the biggest sender into it, never an "other (N agents)" row,
    # with the agent's total, since agent messages start only part of it
    assert agent["contributor"] == {"kind": "sender", "name": "Worker", "value": 9.0, "of": 25.0, "agent": "Worker"}
    assert budget.line(agent, 24).endswith(" Biggest agent sender: Worker started $9.00 of $25.00.")


def test_most_only_when_it_is_most():
    rep = report()
    rep["pairs"]["Worker -> Planner"]["cost"] = 13.0
    (agent,), _ = run({"agent": {"Planner": {"day_usd": 10}}}, rep)
    assert agent["status"] == "OVER"
    assert budget.line(agent, 24).endswith(" Most of it started by messages from Worker ($13.00 of $25.00).")
    rep = report(priced=False)
    (agent,), _ = run({"agent": {"Planner": {"max_coordination": 0.1}}}, rep)
    assert "started 9,000,000 tokens of 25,000,000 tokens." in budget.line(agent, 24)


def test_agent_in_one_room_and_in_every_room():
    rep = report()
    rep["groups"]["agent:Planner | Docs"] = g(work=1, calls=1)
    (all_rooms,), _ = run({"agent": {"planner": {"day_usd": 100}}}, rep)
    (one_room,), _ = run({"agent": {"Planner | docs": {"day_usd": 100}}}, rep)
    assert all_rooms["value"] == 26.0 and one_room["value"] == 1.0


def test_unknown_name_is_a_warning_not_an_error():
    results, warnings = run({"agent": {"Revewer": {"day_usd": 5}}})
    assert results[0]["status"] == "OK" and results[0]["value"] == 0
    assert warnings == ["no calls by an agent named 'Revewer' in the last 24 hours; check the name against the report"]
    assert "no calls by" in budget.line(results[0], 24)
    assert budget.exit_code(results) == 0


def test_unpriced_report():
    rep = report(priced=False)
    (spend, coord), _ = run({"day_usd": 10, "max_coordination": 0.3}, rep)
    assert spend["status"] == "UNPRICED" and "tokensplit prices" in budget.line(spend, 24)
    assert coord["status"] == "OVER" and coord["measure"] == "tokens" and "of tokens" in budget.line(coord, 24)
    assert "tokens of coordination" in budget.line(coord, 24)
    assert budget.exit_code([coord]) == 2 and budget.exit_code([spend]) == 1


def test_empty_window():
    rep = {"groups": {"office": g(calls=0)}, "pairs": {}}
    (spend, coord), warnings = run({"day_usd": 1, "max_coordination": 0.1}, rep)
    assert spend["status"] == coord["status"] == "OK" and not warnings


def test_line_text():
    (spend,), _ = run({"day_usd": 50})
    assert budget.line(spend, 24) == ("OVER office: spend $60.00 in the last 24 hours, limit $50.00. "
                                      "Biggest: Planner (Backend), $25.00.")
    (coord,), _ = run({"room": {"Docs": {"max_coordination": 0.5}}})
    assert budget.line(coord, 24) == "OK   room Docs: coordination 13%, limit 50%."


# --- --init -------------------------------------------------------------------------------------------------

def test_rounding():
    assert budget._round_up_money(37.2) == 38 and budget._round_up_money(3.21) == 3.3
    assert budget._round_up_money(0.042) == 0.05 and budget._round_up_money(40) == 40
    assert budget._round_up_money(0) == 1.0 and budget._round_up_money(0.0001) == 0.01
    assert budget._round_up_share(0.27) == 0.3 and budget._round_up_share(0.30) == 0.3
    assert budget._round_up_share(0.99) == 1.0 and budget._round_up_share(0) == 0.05


def _uncomment(text):
    return "\n".join(line[2:] if line.startswith("# [budget.") or line.startswith("# day_usd") or
                     line.startswith("# max_coordination") else line for line in text.splitlines())


def test_init_round_trips_through_the_parser():
    tomllib = pytest.importorskip("tomllib")
    week = report()  # use it as 7 days: $60/7 = $8.57 a day
    text = budget.init_text(week, 7)
    assert "day_usd = 8.6" in text and "max_coordination = 0.45" in text
    limits = budget.parse(tomllib.loads(text)["budget"])
    assert limits == [("office", None, "day_usd", 8.6), ("office", None, "max_coordination", 0.45)]
    full = budget.parse(tomllib.loads(_uncomment(text))["budget"])
    names = {(s, n) for s, n, _, _ in full}
    assert {("room", "Backend"), ("room", "Docs"), ("agent", "Planner"), ("agent", "Worker"), ("agent", "Writer")} <= names
    # every limit from --init holds for the week it came from
    results, _ = budget.evaluate(week, full, hours=24 * 7)
    assert all(r["status"] == "OK" for r in results), [budget.line(r, 168) for r in results]


def test_init_unpriced_and_odd_names():
    tomllib = pytest.importorskip("tomllib")
    rep = report(priced=False)
    rep["groups"]['agent:Bob "the" \\ builder | Backend'] = g(coord=1, calls=1, tokens={"coordination": 9e9})
    text = budget.init_text(rep, 7)
    assert "day_usd" not in text.split("# Per room")[0] and "of tokens" in text
    parsed = budget.parse(tomllib.loads(_uncomment(text))["budget"])
    assert ("agent", 'Bob "the" \\ builder') in {(s, n) for s, n, _, _ in parsed}


# --- the command ----------------------------------------------------------------------------------------------

def check(argv, rep=None, cwd=None, monkeypatch=None, stalls=(), agents=None):
    if rep is not None:
        monkeypatch.setattr(cli, "build", lambda *a, **k: rep)
    # never this machine's office: no live reading, no office API
    monkeypatch.setattr(cli, "check_stalls", lambda *a, **k: list(stalls))
    import tokensplit.sources as sources
    monkeypatch.setattr(sources, "load_agents", lambda token: dict(agents or {}))
    o, e = io.StringIO(), io.StringIO()
    old = os.getcwd()
    try:
        if cwd:
            os.chdir(cwd)
        with redirect_stdout(o), redirect_stderr(e):
            with pytest.raises(SystemExit) as x:
                cli.main(["check", *argv])
    finally:
        os.chdir(old)
    return x.value.code, o.getvalue(), e.getvalue()


def write_config(tmp_path, section, name="tokensplit.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"budget": section}) if name.endswith(".json") else section)
    return p


def test_check_exit_codes_and_text(tmp_path, monkeypatch):
    write_config(tmp_path, {"day_usd": 100, "max_coordination": 0.5})
    code, out, err = check([], report(), tmp_path, monkeypatch)
    assert code == 0 and out.count("OK ") == 2 and not err
    write_config(tmp_path, {"day_usd": 50, "agent": {"Nobody": {"day_usd": 1}}})
    code, out, err = check([], report(), tmp_path, monkeypatch)
    assert code == 2 and out.startswith("OVER office: spend $60.00") and not err   # the warning is said once,
    assert out.count("no calls by an agent named 'Nobody'") == 1                       # on its own line


def test_check_json(tmp_path, monkeypatch):
    cfg = write_config(tmp_path, {"day_usd": 50, "max_coordination": 0.9})
    code, out, err = check(["--json", "--config", str(cfg)], report(), None, monkeypatch)
    data = json.loads(out)
    assert code == 2 and data["status"] == "over" and data["hours"] == 24 and data["config"] == "tokensplit.json"
    assert [r["status"] for r in data["results"]] == ["OVER", "OK"]
    assert data["results"][0]["contributor"]["name"] == "Planner (Backend)"


@pytest.mark.parametrize("files, argv, says", [
    ({}, [], "no tokensplit.toml or tokensplit.json here"),
    ({"tokensplit.json": {"tools": {"x": "work"}}}, [], "has no [budget] section"),
    ({"tokensplit.json": {"budget": {"day_usd": -1}}}, [], "tokensplit check: error: ./tokensplit.json: [budget] day_usd = -1: must be more than 0"),
    ({"tokensplit.json": {"budget": {"day_usd": 1}}}, ["--hours", "0"], "--hours must be more than 0"),
    ({"tokensplit.json": {"budget": {"day_usd": 1}}}, ["--hours", "soon"], "invalid float value"),
    ({"tokensplit.json": {"budget": {"day_usd": 1}}}, ["--init", "--json"], "leave out --json"),
    ({"tokensplit.json": {"budget": {"day_usd": 1}}}, ["--otel", "x", "--claude-code"], "use only one of"),
])
def test_check_errors_exit_1(tmp_path, monkeypatch, files, argv, says):
    for name, data in files.items():
        (tmp_path / name).write_text(json.dumps(data))
    code, out, err = check(argv, None, tmp_path, monkeypatch)
    assert code == 1 and says in err, err
    if "check: error:" in says:  # config errors: one line, no usage text
        assert err.count("\n") == 1 and "usage:" not in err


def test_check_unpriced_exits_1(tmp_path, monkeypatch):
    write_config(tmp_path, {"day_usd": 5})
    code, out, err = check([], report(priced=False), tmp_path, monkeypatch)
    assert code == 1 and out.startswith("UNPRICED office")


def test_check_without_data_exits_1(tmp_path, monkeypatch):
    write_config(tmp_path, {"day_usd": 5})

    def no_source(*a, **k):
        raise cli.NoSource()
    monkeypatch.setattr(cli, "build", no_source)
    code, out, err = check([], None, tmp_path, monkeypatch)
    assert code == 1 and "tokensplit check: no agent logs found here" in err


def test_check_init(tmp_path, monkeypatch):
    seen = {}

    def fake_build(a, ap, days, since, until, label, otel_days, ov):
        seen.update(days=days, label=label)
        return report()
    monkeypatch.setattr(cli, "build", fake_build)
    code, out, err = check(["--init", "--no-config"], None, tmp_path, monkeypatch)
    assert code == 0 and out.splitlines()[3] == "[budget]" and seen == {"days": 7, "label": "the last 7 days"}


def test_check_end_to_end_on_traces(tmp_path):
    """A real --otel report of the last hour against a JSON config."""
    from test_otel import Trace, doc, office_trace
    t = office_trace()
    shift = int(time.time() * 1e9) - 3600 * 10**9 - int(t.spans[0]["startTimeUnixNano"])
    for s in t.spans:
        s["startTimeUnixNano"] = str(int(s["startTimeUnixNano"]) + shift)
        s["endTimeUnixNano"] = str(int(s["endTimeUnixNano"]) + shift)
    old = Trace("f" * 32)  # two days ago: outside the window
    old.chat(1, old.agent("agent-a", 0, 5), inp=10**9)
    for s in old.spans:
        s["startTimeUnixNano"] = str(int(s["startTimeUnixNano"]) + shift - 2 * 86400 * 10**9)
        s["endTimeUnixNano"] = str(int(s["endTimeUnixNano"]) + shift - 2 * 86400 * 10**9)
    traces = tmp_path / "t.json"
    traces.write_text(json.dumps(doc(t, old)))
    cfg = write_config(tmp_path, {"day_usd": 0.01, "max_coordination": 0.9,
                                  "agent": {"AGENT-B": {"max_coordination": 0.5}}})
    o, e = io.StringIO(), io.StringIO()
    with redirect_stdout(o), redirect_stderr(e), pytest.raises(SystemExit) as x:
        cli.main(["check", "--otel", str(traces), "--config", str(cfg), "--json"])
    data = json.loads(o.getvalue())
    assert x.value.code == 2, e.getvalue()
    spend, coord, agent_b = data["results"]
    assert spend["status"] == "OVER" and 0.01 < spend["value"] < 1      # the old 1B-token call is not counted
    assert coord["status"] == "OK" and agent_b["status"] == "OK"


# --- #100: hour_usd, stalls in progress, ids ----------------------------------------------------------------

def test_parse_hour_usd_and_stalls():
    limits = budget.parse({"hour_usd": 10, "stalls": False, "room": {"Backend": {"hour_usd": 2.5}}})
    assert limits == [("office", None, "hour_usd", 10.0), ("room", "Backend", "hour_usd", 2.5)]
    assert budget.options({"stalls": False}) == {"stalls": False}
    assert budget.options({}) == {"stalls": True} and budget.options(None) == {"stalls": True}
    with pytest.raises(budget.BudgetError, match="hour_usd = 0: must be more than 0"):
        budget.parse({"hour_usd": 0})
    with pytest.raises(budget.BudgetError, match="stalls = 'yes': must be true or false"):
        budget.parse({"stalls": "yes"})
    with pytest.raises(budget.BudgetError, match="unknown key 'stalls'"):  # an office-wide switch only
        budget.parse({"agent": {"A": {"stalls": False}}})


def hour_report():
    """The last hour: office $12, all of it Worker's."""
    return {"groups": {"office": g(work=12, calls=5), "room:Backend": g(work=12, calls=5),
                       "agent:Worker | Backend": g(work=12, calls=5)}, "pairs": {}}


def test_hour_usd_uses_the_last_hour_whatever_hours_says():
    limits = budget.parse({"hour_usd": 10, "day_usd": 200, "agent": {"Planner": {"hour_usd": 1}}})
    results, warnings = budget.evaluate(report(), limits, 12, hour_report())
    hour, day, planner = results
    assert (hour["status"], hour["value"], hour["limit_window"]) == ("OVER", 12.0, 10.0)
    assert hour["contributor"]["name"] == "Worker (Backend)"
    assert budget.line(hour, 12) == ("OVER office: spend $12.00 in the last hour, limit $10.00. "
                                     "Biggest: Worker (Backend), $12.00.")
    assert day["status"] == "OK" and day["limit_window"] == 100.0   # day_usd scales to the 12 h window
    # Planner spent nothing in the last hour, but is in the day's report: no unknown-name warning
    assert planner["status"] == "OK" and planner["value"] == 0 and not warnings


def frame(now_ms, minutes=12):
    return {"stalls": [{"agent": "Worker 2", "room": "Backend", "what": "Bash: gh", "count": 7, "cost": 0.84,
                        "first": now_ms - minutes * 60000, "last": now_ms - 30000}]}


def test_stall_results_and_line():
    (r,) = budget.stall_results(frame(1_000_000_000), 1_000_000_000)
    assert (r["kind"], r["scope"], r["name"], r["room"], r["status"], r["count"]) == \
        ("stall", "agent", "Worker 2", "Backend", "OVER", 7)
    assert budget.line(r, 24) == ("OVER agent Worker 2 (Backend): stalled for 12 min, 7 repeated Bash: gh calls "
                                  "with nothing new ($0.84).")
    assert budget.exit_code([r]) == 2
    (r,) = budget.stall_results(frame(1_000_000_000, minutes=0.5), 1_000_000_000)
    assert "stalled for under a minute" in budget.line(r, 24)
    assert budget.stall_results({"stalls": []}, 0) == []


AGENTS = {"agent-1": {"name": "Planner", "room": "Backend", "room_id": "room-b"},
          "agent-2": {"name": "Worker", "room": "Backend", "room_id": "room-b"},
          "agent-3": {"name": "Writer", "room": "Docs", "room_id": "room-d"},
          "agent-4": {"name": "Worker 2", "room": "Backend", "room_id": "room-b"},
          "agent-5": {"name": "Helper", "room": "Backend", "room_id": "room-b"},
          "agent-6": {"name": "Helper", "room": "Docs", "room_id": "room-d"},
          "agent-7": {"name": "Gone", "room": "Attic (killed)", "room_id": "room-a"}}


def test_add_ids():
    limits = budget.parse({"day_usd": 50, "room": {"docs": {"day_usd": 1}, "Attic (killed)": {"day_usd": 1}},
                           "agent": {"worker": {"day_usd": 1}, "Helper": {"day_usd": 1},
                                     "Helper | Docs": {"day_usd": 1}}})
    results, _ = budget.evaluate(report(), limits, 24)
    results += budget.stall_results(frame(10**9), 10**9)
    budget.add_ids(results, AGENTS)
    office, docs, attic, worker, helper, helper_docs, stall = results
    assert "agent_id" not in office and office["contributor"]["agent_id"] == "agent-1"
    assert office["contributor"]["room_id"] == "room-b"
    assert docs["room_id"] == "room-d" and attic["room_id"] is None   # a removed agent's room is not a room
    assert (worker["agent_id"], worker["room_id"]) == ("agent-2", "room-b")
    assert (helper["agent_id"], helper["room_id"]) == (None, None)
    assert helper["agents"] == [{"agent_id": "agent-5", "room_id": "room-b"}, {"agent_id": "agent-6", "room_id": "room-d"}]
    assert (helper_docs["agent_id"], helper_docs["room_id"]) == ("agent-6", "room-d")
    assert (stall["agent_id"], stall["room_id"]) == ("agent-4", "room-b")


def test_check_json_with_ids_hour_and_stalls(tmp_path, monkeypatch):
    write_config(tmp_path, {"hour_usd": 10, "room": {"Backend": {"day_usd": 100}}})
    calls = []

    def fake_build(a, ap, days, since, until, label, otel_days, ov):
        calls.append(label)
        return hour_report() if label == "Last hour" else report()
    monkeypatch.setattr(cli, "build", fake_build)
    now_ms = int(time.time() * 1000)
    code, out, err = check(["--json"], None, tmp_path, monkeypatch, stalls=budget.stall_results(frame(now_ms), now_ms),
                           agents=AGENTS)
    data = json.loads(out)
    assert code == 2 and calls == ["Last 24 hours", "Last hour"]
    hour, room, stall = data["results"]
    assert hour["kind"] == "hour_usd" and hour["status"] == "OVER" and hour["contributor"]["agent_id"] == "agent-2"
    assert room["scope"] == "room" and room["room_id"] == "room-b" and room["status"] == "OK"
    assert stall["kind"] == "stall" and stall["agent_id"] == "agent-4" and stall["room_id"] == "room-b"
    assert {k for k in json.dumps(data).split('"') if k.endswith("_id")} == {"agent_id", "room_id"}


def test_check_without_ids_outside_isomux(tmp_path, monkeypatch):
    write_config(tmp_path, {"day_usd": 50, "stalls": False})
    code, out, err = check(["--json", "--claude-code", str(tmp_path)], report(), tmp_path, monkeypatch, agents=AGENTS)
    data = json.loads(out)
    assert code == 2 and "agent_id" not in out and "room_id" not in out
    assert data["results"][0]["contributor"]["name"] == "Planner (Backend)"


def test_stalls_switch_and_traces(tmp_path, monkeypatch):
    now_ms = int(time.time() * 1000)
    write_config(tmp_path, {"stalls": True})  # stalls only: a valid [budget]
    code, out, err = check([], report(), tmp_path, monkeypatch, stalls=budget.stall_results(frame(now_ms), now_ms))
    assert code == 2 and out.startswith("OVER agent Worker 2 (Backend): stalled for 12 min")
    code, out, err = check([], report(), tmp_path, monkeypatch)
    assert code == 0 and out == ""
    write_config(tmp_path, {"stalls": False})
    code, out, err = check([], report(), tmp_path, monkeypatch)
    assert code == 1 and "no [budget] section with a limit" in err
    write_config(tmp_path, {"day_usd": 100})
    code, out, err = check(["--json", "--otel", "x"], report(), tmp_path, monkeypatch,
                           stalls=budget.stall_results(frame(now_ms), now_ms))
    data = json.loads(out)
    assert code == 0 and data["warnings"] == ["stalls in progress are not measured from traces"]


def test_stall_in_progress_end_to_end(tmp_path):
    """A synthetic Claude Code session polling CI with nothing new, just now: check reports the stall."""
    import random
    from datetime import datetime, timedelta, timezone
    from tokensplit.demo import Session
    now = datetime.now(timezone.utc)
    s = Session("claude-sonnet-5-5", now - timedelta(minutes=7), random.Random(3))
    s.prompt("Wait for CI to finish.", gap=0)
    s.call([("Bash", {"command": "gh pr checks 7"}, "pending", False)], gap=1)
    for _ in range(5):
        s.call([("Bash", {"command": "sleep 60; gh pr checks 7"}, "pending", False)], gap=1)
    path = tmp_path / ".claude" / "projects" / "-work-cart" / "waiter.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in s.entries))
    cfg = write_config(tmp_path, {"day_usd": 1000})
    o, e = io.StringIO(), io.StringIO()
    with redirect_stdout(o), redirect_stderr(e), pytest.raises(SystemExit) as x:
        cli.main(["check", "--claude-code", str(tmp_path / ".claude"), "--config", str(cfg), "--json"])
    data = json.loads(o.getvalue())
    assert x.value.code == 2, e.getvalue()
    day, stall = data["results"]
    assert day["status"] == "OK"
    assert stall["kind"] == "stall" and stall["what"] == "Bash: gh" and stall["count"] >= 2 and 3 <= stall["minutes"] <= 8
    assert "agent_id" not in stall
