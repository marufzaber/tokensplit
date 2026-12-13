# SPDX-License-Identifier: Apache-2.0
"""tokensplit watch (#87): incremental reading, settled calls, agent state, frames. Synthetic data only."""
import json, os, random, time
from datetime import datetime, timedelta, timezone

import pytest

from tokensplit import cli, claude_code, live
from tokensplit.attribute import parse_session
from tokensplit.demo import Session

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
MIN = 60_000


def lines(sess):
    return [json.dumps(e, separators=(",", ":")) + "\n" for e in sess.entries]


def work_session(start, n=6):
    """A worker: a prompt, then n calls of real work (different tests each time)."""
    s = Session("claude-sonnet-5-5", start, random.Random(1))
    s.prompt("Fix the cart tests, then report back.", gap=0)
    for i in range(n):
        s.call([("Bash", {"command": f"pytest tests/test_cart.py -k case{i}"}, f"{i} passed", False)], gap=1)
    return s


def path_in(claude_dir, name):
    p = os.path.join(claude_dir, "projects", "-work-cart", name + ".jsonl")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def live_session(path):
    return live.LiveSession(claude_code.file_job(path, False, 0, None, lambda *a: None),
                            claude_code.classify_plain_prompt)


def test_tail_reads_only_new_complete_lines(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text('{"type":"user","message":{"content":"a"}}\n{"type":"user","mess')
    t = live.Tail(str(p))
    assert len(t.read()) == 1
    assert t.read() == []                       # nothing new
    with open(p, "a") as fh:
        fh.write('age":{"content":"b"}}\n{"type":"progress"}\n')
    new = t.read()
    assert [e["message"]["content"] for e in new] == ["b"]  # the split line, joined; other types skipped
    p.write_text("")                            # truncated: read again from the start
    assert t.read() is None


def test_growing_transcript_matches_a_full_parse(tmp_path):
    sess = work_session(NOW - timedelta(minutes=30), n=8)
    sess.call([("Bash", {"command": "pytest tests/test_cart.py -k case7"}, "7 passed", False)], gap=1)  # identical: waste
    sess.call([("Edit", {"file_path": "cart.py", "old_string": "a", "new_string": "b"}, "ok", False)], gap=1)
    p = path_in(str(tmp_path), "s1")
    text = "".join(lines(sess))
    cut = len(text) // 2 + 7                    # mid-line
    with open(p, "w") as fh:
        fh.write(text[:cut])
    ls = live_session(p)
    ls.update(0)
    first = ls.records(0, 2 ** 62, {})
    with open(p, "a") as fh:
        fh.write(text[cut:])
    ls.update(0)
    got = ls.records(0, 2 ** 62, {})
    want = list(parse_session(p, 0, prompt_classifier=claude_code.classify_plain_prompt))
    assert 0 < len(first) < len(got) == len(want)
    assert [r["label"] for r in got] == [r["label"] for r in want]
    assert "waste" in [r["label"] for r in got]
    for g, w in zip(got, want):
        assert sum(g["cost"].values()) == pytest.approx(sum(w["cost"].values()))
        for b in g["cost"]:
            assert g["cost"][b] == pytest.approx(w["cost"][b], abs=1e-9), b
    assert [r["settled"] for r in got] == [True] * (len(got) - 1) + [False]  # the last call is pending
    assert got[-1]["last"] == "Edit"


def test_settled_calls_drop_tool_text(tmp_path):
    sess = work_session(NOW - timedelta(minutes=10))
    p = path_in(str(tmp_path), "s1")
    with open(p, "w") as fh:
        fh.writelines(lines(sess))
    ls = live_session(p)
    ls.update(0)
    assert len(ls.parser.calls) == 1 and len(ls.parser.results) <= 1  # only the pending call keeps its results
    assert all("input" not in b for c in ls.parser.cur_turn["calls"][:-1] for b in c["tools"])
    ls.update(NOW_MS - 3 * MIN)                 # calls before the window are forgotten
    assert all(s["ts"] >= NOW_MS - 3 * MIN for s in ls.done)


def test_replaced_file_is_read_again(tmp_path):
    p = path_in(str(tmp_path), "s1")
    with open(p, "w") as fh:
        fh.writelines(lines(work_session(NOW - timedelta(minutes=10), n=6)))
    ls = live_session(p)
    ls.update(0)
    tmp = p + ".new"
    with open(tmp, "w") as fh:
        fh.writelines(lines(work_session(NOW - timedelta(minutes=10), n=2)))
    os.replace(tmp, p)                          # a new inode
    ls.update(0)
    assert len(ls.records(0, 2 ** 62, {})) == 2


def rec(ts, label, settled=True):
    return {"ts": ts, "label": label, "settled": settled}


@pytest.mark.parametrize("labels, state", [
    (["work", "work", "coordination"], "working"),
    (["coordination", "monitoring", "work"], "coordinating"),
    (["work", "coordination"], "coordinating"),          # a tie: the latest call decides
    (["mixed", "mixed", "work"], "working"),
    (["work", "stall", "stall", "waste"], "stalled"),
    (["stall", "stall", "stall", "work"], "working"),    # the latest settled call is new work
])
def test_agent_state(labels, state):
    recs = [rec(NOW_MS - (len(labels) - i) * 20_000, lab) for i, lab in enumerate(labels)]
    assert live.agent_state(recs, NOW_MS) == state


def test_agent_state_idle_and_pending():
    assert live.agent_state([rec(NOW_MS - 6 * MIN, "work")], NOW_MS) == "idle"
    # a pending call is never part of a stall run: it has not been judged yet
    recs = [rec(NOW_MS - 60_000, "work"), rec(NOW_MS - 40_000, "stall"), rec(NOW_MS - 20_000, "stall", False)]
    assert live.agent_state(recs, NOW_MS) == "working"


def test_office_route():
    r = live.office_route('curl -s -X POST "localhost:4000/api/agents/agent-17-ab/messages?steer=1" --data-binary @-')
    assert r == "POST /api/agents/:id/messages"
    assert live.office_route('curl -s localhost:4000/api/tasks/T42 -H "x: y"') == "GET /api/tasks/:id"
    assert live.office_route("curl -s localhost:4000/api/memory -d '{}'") == "POST /api/memory"
    assert live.office_route("curl -s localhost:4000/api/agents/a1/secretword") == "GET /api/agents/:id/:id"
    assert live.office_route("curl -s localhost:4000/api/somethingnew/x") == "office API"
    assert live.office_route("pytest -q") is None


def office(claude_dir):
    """Four made-up agents (one Claude Code session each, as teammates would be): working, coordinating,
    stalled, idle."""
    rng = random.Random(3)
    w = work_session(NOW - timedelta(minutes=9), n=6)
    c = Session("claude-opus-5-5", NOW - timedelta(minutes=8), rng)
    c.prompt("Plan the refactor and hand out the steps.", gap=0)
    for i in range(4):
        c.call([("SendMessage", {"to": f"worker-{i}", "message": "take step %d" % i}, "sent", False)], gap=1)
    s = Session("claude-sonnet-5-5", NOW - timedelta(minutes=9), rng)
    s.prompt("Wait for CI to finish.", gap=0)
    s.call([("Bash", {"command": "gh pr checks 7"}, "pending", False)], gap=1)
    for _ in range(4):
        s.call([("Bash", {"command": "sleep 60; gh pr checks 7"}, "pending", False)], gap=1)
    s.call([("Bash", {"command": "sleep 60; gh pr checks 7"}, "pending", False)], gap=1)
    i = work_session(NOW - timedelta(minutes=50), n=3)
    for name, sess in (("worker", w), ("planner", c), ("waiter", s), ("early", i)):
        with open(path_in(claude_dir, name), "w") as fh:
            fh.writelines(lines(sess))
        os.utime(path_in(claude_dir, name), (NOW.timestamp(), NOW.timestamp()))  # watch skips files not touched in the window


def test_frame_states_and_stalls(tmp_path, monkeypatch):
    office(str(tmp_path))
    monkeypatch.setattr(claude_code, "_name", lambda n, default: n or default)
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    fr = w.tick(NOW_MS)
    assert len(fr["rows"]) == 1  # plain Claude Code: every main session is the agent "main"
    by_state = {}
    for path, s in w.sessions.items():
        by_state[os.path.basename(path)] = live.agent_state(s.records(NOW_MS - 60 * MIN, NOW_MS, {}), NOW_MS)
    assert by_state == {"worker.jsonl": "working", "planner.jsonl": "coordinating", "waiter.jsonl": "stalled",
                        "early.jsonl": "idle"}
    assert fr["rows"][0]["state"] != "stalled" and not fr["stalls"]  # one stalled session of four: the agent is not


def frame_for(tmp_path):
    office(str(tmp_path))
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    w.tick(NOW_MS)
    recs = {}
    for path, s in w.sessions.items():  # one row per session, named after the file
        recs[(os.path.basename(path)[:-6], "cart")] = s.records(NOW_MS - 60 * MIN, NOW_MS, {})
    return live.build_frame(recs, NOW_MS, 60 * MIN)


SNAPSHOT = """\
tokensplit watch · last 60 min · 12:00:00
$0.39 · 19 model calls · coordination 39% · 3 of 4 agents active

Agent                       Spend  Rate/h  Work Coord Other  State        Last
planner (cart)              $0.15   $0.92    0%  100%    0%  coordinating SendMessage · 3m ago
worker (cart)               $0.09   $0.53   39%    0%   61%  working      Bash: pytest · 2m ago
waiter (cart)               $0.08   $0.49   13%    0%   87%  stalled      Bash: gh · 2m ago
early (cart)                $0.07   $0.00   27%    0%   73%  idle         Bash: pytest · 47m ago

Stalls in progress:
  waiter: Bash: gh repeated 3 times with nothing new, since 6 min ago, $0.02"""


def test_frame_text_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        text = live.frame_text(frame_for(tmp_path))
    finally:
        monkeypatch.undo()
        time.tzset()
    assert text == SNAPSHOT
    assert max(len(r) for r in text.split("\n")) <= live.WIDTH


def test_html_page(tmp_path):
    fr = frame_for(tmp_path)
    fr["rows"][0]["agent"] = "<b>x</b>"
    out = tmp_path / "w.html"
    live.write_html(fr, 30, str(out))
    page = out.read_text()
    assert '<meta http-equiv=refresh content="30">' in page and "&lt;b&gt;x&lt;/b&gt;" in page
    assert "<b>x</b>" not in page and "Stalls in progress" in page and not os.path.exists(str(out) + ".tmp")


def test_cli_once(tmp_path, capsys):
    claude_dir = str(tmp_path / ".claude")
    sess = work_session(datetime.now(timezone.utc) - timedelta(minutes=8), n=4)
    with open(path_in(claude_dir, "s1"), "w") as fh:
        fh.writelines(lines(sess))
    page = tmp_path / "w.html"
    cli.main(["watch", "--once", "--claude-code", claude_dir, "--no-config", "--html", str(page)])
    out = capsys.readouterr().out
    assert out.startswith("tokensplit watch · last 60 min") and "\x1b[" not in out
    assert "main (cart)" in out or "main" in out
    assert "working" in out and page.exists()


def test_cli_empty_window(tmp_path, capsys):
    claude_dir = str(tmp_path / ".claude")
    os.makedirs(os.path.join(claude_dir, "projects"))
    cli.main(["watch", "--once", "--claude-code", claude_dir, "--no-config", "--minutes", "5"])
    assert "No model calls in the last 5 minutes." in capsys.readouterr().out


def test_isomux_office_names_agents_like_the_report(tmp_path, monkeypatch):
    from conftest import FAKE_API, OFFICE, PROJECTS, TS, fake_urlopen
    from tokensplit import sources
    monkeypatch.setattr(live, "claude_projects", lambda home=None: [PROJECTS])
    monkeypatch.setattr(live, "isomux_logs", lambda home=None: os.path.join(OFFICE, "logs"))
    monkeypatch.setattr(sources.urllib.request, "urlopen", fake_urlopen(FAKE_API))
    monkeypatch.setenv("ISOMUX_AGENT_TOKEN", "test-token")
    report = TS.run_profile(monkeypatch, tmp_path / "r.json")
    w = live.Watch("isomux", minutes=10 ** 8, scope="all")  # the fixture's calls are old: a window back to 1970
    fr = w.tick()
    names = {(r["agent"], r["room"]) for r in fr["rows"]}
    agents = {tuple(k[len("agent:"):].split(" | ")) for k in report["groups"] if k.startswith("agent:")}
    assert names == agents
    office = sum(report["groups"]["office"]["cost"].values())
    assert fr["office"]["calls"] == report["groups"]["office"]["calls"]
    assert fr["office"]["cost"] == pytest.approx(office)  # labels can differ (pending calls), totals cannot


def test_scope_mine_needs_the_office_api(monkeypatch):
    from tokensplit.attribute import ScopeError
    monkeypatch.setattr(live, "load_agents", lambda token: {})
    with pytest.raises(ScopeError):
        live.Watch("isomux", scope="mine").tick()


def test_open_tool_call_reads_as_working():
    recs = [rec(NOW_MS - 8 * MIN, "work"), dict(rec(NOW_MS - 7 * MIN, "work", False), open_tool=True)]
    assert live.agent_state(recs, NOW_MS) == "working"           # 7 minutes into a test run: not idle
    recs[-1]["open_tool"] = False
    assert live.agent_state(recs, NOW_MS) == "idle"


def test_open_tool_call_older_than_the_cap_reads_as_idle(tmp_path):
    # #94: an agent killed mid-tool must not read as working until the call leaves the window
    sess = work_session(NOW - timedelta(minutes=40), n=3)
    p = path_in(str(tmp_path), "s1")
    with open(p, "w") as fh:
        fh.writelines(lines(sess)[:-1])         # the last tool result never arrives
    os.utime(p, (NOW.timestamp(), NOW.timestamp()))
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    rows = w.tick(NOW_MS)["rows"]
    assert rows[0]["state"] == "idle"
    assert w.tick(NOW_MS - 15 * MIN)["rows"][0]["state"] == "working"  # 22 minutes in: still a long tool call


def test_open_tool_flag_on_the_pending_call(tmp_path):
    sess = work_session(NOW - timedelta(minutes=10), n=3)
    p = path_in(str(tmp_path), "s1")
    ls_lines = lines(sess)
    with open(p, "w") as fh:
        fh.writelines(ls_lines[:-1])           # the last tool result has not arrived
    ls = live_session(p)
    ls.update(0)
    assert ls.records(0, 2 ** 62, {})[-1]["open_tool"] is True
    with open(p, "a") as fh:
        fh.write(ls_lines[-1])
    ls.update(0)
    assert ls.records(0, 2 ** 62, {})[-1]["open_tool"] is False


def test_tail_byte_by_byte_across_a_multibyte_character(tmp_path):
    line = json.dumps({"type": "user", "message": {"content": "café ✓ 日本"}}, ensure_ascii=False) + "\n"
    data = (line * 2).encode()
    p = tmp_path / "t.jsonl"
    p.write_bytes(b"")
    t, got = live.Tail(str(p)), []
    for i in range(len(data)):
        with open(p, "ab") as fh:
            fh.write(data[i:i + 1])
        got += t.read()
    assert [e["message"]["content"] for e in got] == ["café ✓ 日本"] * 2


def test_last_column_never_shows_command_text(tmp_path):
    canary = "CANARY-watch-91f2"
    s = Session("claude-sonnet-5-5", NOW - timedelta(minutes=6), random.Random(5))
    s.prompt("go", gap=0)
    calls = [
        ("Bash", {"command": f"pytest tests/{canary}.py -k {canary}"}),
        ("Bash", {"command": f"{canary}=1 ./{canary}.sh --flag={canary}"}),
        ("Read", {"file_path": f"/home/x/{canary}/secret.txt"}),
        ("Bash", {"command": f'curl -s -X POST "localhost:4000/api/agents/{canary}/messages?x={canary}" -d @-'}),
        ("Bash", {"command": f'curl -s "localhost:4000/api/{canary}/{canary}?q={canary}"'}),
        ("SendMessage", {"to": canary, "message": canary}),
    ]
    for name, tin in calls:
        s.call([(name, tin, canary, False)], gap=0.5)
    with open(path_in(str(tmp_path), "s1"), "w") as fh:
        fh.writelines(lines(s))
    os.utime(path_in(str(tmp_path), "s1"), (NOW.timestamp(), NOW.timestamp()))
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    w.tick(NOW_MS)
    ls = next(iter(w.sessions.values()))
    lasts = [r["last"] for r in ls.records(0, 2 ** 62, {})]
    assert lasts == ["Bash: pytest", "Bash: other", "Read", "POST /api/agents/:id/messages", "office API",
                     "SendMessage"]
    fr = w.tick(NOW_MS)
    out = tmp_path / "w.html"
    live.write_html(fr, 30, str(out))
    assert canary not in live.frame_text(fr) and canary not in out.read_text()


def test_two_sessions_of_one_agent_are_one_row(tmp_path):
    # a handoff or /clear starts a new session for the same agent
    for name, start in (("before", NOW - timedelta(minutes=40)), ("after", NOW - timedelta(minutes=10))):
        with open(path_in(str(tmp_path), name), "w") as fh:
            fh.writelines(lines(work_session(start, n=3)))
        os.utime(path_in(str(tmp_path), name), (NOW.timestamp(), NOW.timestamp()))
    fr = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path)).tick(NOW_MS)
    assert [r["agent"] for r in fr["rows"]] == ["main"] and fr["office"]["calls"] == 6


def test_deleted_file_keeps_its_spend_and_old_readers_are_dropped(tmp_path):
    p = path_in(str(tmp_path), "s1")
    with open(p, "w") as fh:
        fh.writelines(lines(work_session(NOW - timedelta(minutes=10), n=3)))
    os.utime(p, (NOW.timestamp(), NOW.timestamp()))
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    before = w.tick(NOW_MS)["office"]
    os.remove(p)
    after = w.tick(NOW_MS)["office"]
    assert after["calls"] == before["calls"] == 3 and after["cost"] == pytest.approx(before["cost"])
    assert not w.sessions
    assert w.tick(NOW_MS + 61 * MIN)["office"]["calls"] == 0 and not w.retired  # aged out
    q = path_in(str(tmp_path), "s2")
    with open(q, "w") as fh:
        fh.writelines(lines(work_session(NOW - timedelta(minutes=10), n=3)))
    os.utime(q, (NOW.timestamp(), NOW.timestamp()))
    w.tick(NOW_MS)
    assert len(w.sessions) == 1
    w.tick(NOW_MS + 61 * MIN)                   # not written for longer than the window
    assert not w.sessions


def test_fixed_now_matches_report_for_the_same_hour(tmp_path):
    office(str(tmp_path))
    until = NOW - timedelta(minutes=3)          # a closed hour that cuts through the sessions
    since = until - timedelta(minutes=60)
    fr = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path)).tick(int(until.timestamp() * 1000))
    r = claude_code.build_report(claude_dir=str(tmp_path), since=since, until=until, now=NOW)
    g = r["groups"]["office"]
    assert fr["office"]["calls"] == g["calls"]
    assert fr["office"]["cost"] == pytest.approx(sum(g["cost"].values()), abs=1e-9)
    assert fr["office"]["tokens"] == pytest.approx(sum(g["tokens"].values()))


def test_cli_no_data_and_missing_folder(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "default_source", lambda home=None: None)
    with pytest.raises(SystemExit) as e:
        cli.main(["watch", "--once", "--no-config"])
    assert e.value.code == 2 and "tokensplit doctor" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        cli.main(["watch", "--once", "--no-config", "--claude-code", str(tmp_path / "none")])
    assert e.value.code == 2 and "no Claude Code projects folder" in capsys.readouterr().err


def test_cli_fixed_now(tmp_path, capsys):
    office(str(tmp_path))
    cli.main(["watch", "--once", "--no-config", "--claude-code", str(tmp_path), "--now", NOW.isoformat()])
    out = capsys.readouterr()
    assert "model calls" in out.out and "reading 4 sessions" in out.err


# --- tool side costs in the header (#96) -------------------------------------------------------------

def _record(sess, *others, extra_usd=0.0, extra_cache=0):
    """A cost record covering sess's entries so far and the other sessions' (sub-agents), plus extra_usd
    of side costs; extra_cache restates cache reads the transcripts do not have (a resumed session)."""
    from tokensplit.pricing import BUILTIN, cost
    visible, cr = 0.0, {}
    for s in (sess,) + others:
        for e in s.entries:
            if e["type"] == "assistant":
                m, u = e["message"]["model"], e["message"]["usage"]
                visible += cost(m, u, BUILTIN) or 0.0
                cr[m] = cr.get(m, 0) + u["cache_read_input_tokens"]
    m = sess.model
    cr[m] = cr.get(m, 0) + extra_cache
    sess.entries.append({"type": "cost-state", "totalCostUSD": visible + extra_usd,
                         "modelUsage": {k: {"cacheReadInputTokens": v} for k, v in cr.items()}})


def side_office(claude_dir):
    """lagging: its record is followed by more calls; with-sub: a sub-agent that ended two hours ago,
    covered by the main file's record at its end; resumed: a record restating earlier cache reads."""
    lag = work_session(NOW - timedelta(minutes=50), n=4)
    _record(lag, extra_usd=0.40)
    for i in range(3):
        lag.call([("Bash", {"command": f"pytest -k more{i}"}, "ok", False)], gap=1)
    lag.write(path_in(claude_dir, "lagging"))
    sub = work_session(NOW - timedelta(hours=3), n=3)
    sub_path = os.path.join(claude_dir, "projects", "-work-cart", "with-sub", "subagents", "agent-a1.jsonl")
    sub.write(sub_path)
    old = (NOW - timedelta(hours=2)).timestamp()
    os.utime(sub_path, (old, old))
    main = work_session(NOW - timedelta(minutes=40), n=3)
    _record(main, sub, extra_usd=0.20)
    main.write(path_in(claude_dir, "with-sub"))
    res = work_session(NOW - timedelta(minutes=30), n=2)
    _record(res, extra_usd=5.0, extra_cache=10 ** 7)
    res.write(path_in(claude_dir, "resumed"))
    for name in ("lagging", "with-sub", "resumed"):
        os.utime(path_in(claude_dir, name), (NOW.timestamp(), NOW.timestamp()))


@pytest.mark.parametrize("minutes_before", [0, 25, 45])
def test_side_costs_match_report_for_the_same_hour(tmp_path, minutes_before):
    side_office(str(tmp_path))
    until = NOW - timedelta(minutes=minutes_before)
    fr = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path)).tick(int(until.timestamp() * 1000))
    r = claude_code.build_report(claude_dir=str(tmp_path), since=until - timedelta(minutes=60), until=until, now=NOW)
    sc = r["side_costs"]
    assert fr["office"]["side"] == pytest.approx(sc["cost"], abs=1e-9)
    assert fr["office"]["side_unverified"] == sc["sessions_unverified"]
    assert fr["office"]["cost"] == pytest.approx(sum(r["groups"]["office"]["cost"].values()), abs=1e-9)
    assert_rows_match(fr, r)


def assert_rows_match(fr, r):
    """Per agent: the frame's rows and the report's agent groups, same calls' cost and tokens."""
    want = {tuple(k[len("agent:"):].split(" | ")): g for k, g in r["groups"].items() if k.startswith("agent:")}
    got = {(row["agent"], row["room"]): row for row in fr["rows"]}
    assert set(got) == set(want)
    for k, row in got.items():
        assert row["cost"] == pytest.approx(sum(want[k]["cost"].values()), abs=1e-9), k
        assert row["tokens"] == pytest.approx(sum(want[k]["tokens"].values())), k


def test_side_costs_in_the_header(tmp_path):
    side_office(str(tmp_path))
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    fr = w.tick(NOW_MS)
    # lagging: all 0.40 (its covered calls are in the window); with-sub: the share of the main file's
    # calls (its sub-agent's calls are before the window); resumed: unverified, nothing added
    assert fr["office"]["side_unverified"] == 1
    assert 0.40 < fr["office"]["side"] < 0.60
    head = live.frame_text(fr).split("\n")[1]
    assert f"+ ${fr['office']['side']:.2f} tool side costs · " in head
    assert "tool side costs" in live.frame_html(fr, 30)
    assert any(f.endswith("agent-a1.jsonl") for f in w.sessions)  # read for its session's record, though old


def test_no_side_costs_part_without_side_costs(tmp_path):
    office(str(tmp_path))
    fr = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path)).tick(NOW_MS)
    assert fr["office"]["side"] == 0 and "side costs" not in live.frame_text(fr)


@pytest.mark.parametrize("scope", ["all", "mine"])
def test_isomux_side_costs_per_agent_and_scope(tmp_path, monkeypatch, scope):
    """The fixture office plus an out-of-scope session with side costs of its own: the header's side
    costs equal report's for each scope, so --scope mine leaves that session out; rows match per agent."""
    import shutil
    from conftest import OFFICE
    import conftest as TS
    from tokensplit import sources
    office_dir = str(tmp_path / "office")
    shutil.copytree(OFFICE, office_dir)
    projects = os.path.join(office_dir, "provider-homes", "p1", "claude", "projects")
    other = work_session(datetime.now(timezone.utc) - timedelta(minutes=30), n=3)  # watch's window ends now
    _record(other, extra_usd=0.70)
    other.write(os.path.join(projects, "-home-fixture", "s-out-of-scope.jsonl"))  # no agent maps it: unmapped
    monkeypatch.setattr(live, "claude_projects", lambda home=None: [projects])
    monkeypatch.setattr(live, "isomux_logs", lambda home=None: os.path.join(office_dir, "logs"))
    r = TS.run_profile(monkeypatch, tmp_path / "r.json", office=office_dir, args=["--scope", scope])
    fr = live.Watch("isomux", minutes=10 ** 8, scope=scope).tick()
    assert fr["office"]["side"] == pytest.approx(r["side_costs"]["cost"], abs=1e-9)
    assert fr["office"]["side_unverified"] == r["side_costs"]["sessions_unverified"]
    assert (fr["office"]["side"] > 1.0) == (scope == "all")   # 0.70 of it is the out-of-scope session's
    assert_rows_match(fr, r)
