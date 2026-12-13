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
    first = ls.records(0, {})
    with open(p, "a") as fh:
        fh.write(text[cut:])
    ls.update(0)
    got = ls.records(0, {})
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
    assert len(ls.records(0, {})) == 2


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
    # a pending call is never part of a stall run
    recs = [rec(NOW_MS - 60_000, "stall"), rec(NOW_MS - 40_000, "stall"), rec(NOW_MS - 20_000, "work", False)]
    assert live.agent_state(recs, NOW_MS) == "working"


def test_office_route():
    r = live.office_route('curl -s -X POST "localhost:4000/api/agents/agent-17-ab/messages?steer=1" --data-binary @-')
    assert r == "POST /api/agents/:id/messages"
    assert live.office_route('curl -s localhost:4000/api/tasks/T42 -H "x: y"') == "GET /api/tasks/:id"
    assert live.office_route("curl -s localhost:4000/api/memory -d '{}'") == "POST /api/memory"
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
        by_state[os.path.basename(path)] = live.agent_state(s.records(NOW_MS - 60 * MIN, {}), NOW_MS)
    assert by_state == {"worker.jsonl": "working", "planner.jsonl": "coordinating", "waiter.jsonl": "stalled",
                        "early.jsonl": "idle"}
    assert fr["stalls"] and fr["stalls"][0]["what"] == "Bash: gh" and fr["stalls"][0]["count"] >= 2


def frame_for(tmp_path):
    office(str(tmp_path))
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    w.tick(NOW_MS)
    recs = {}
    for path, s in w.sessions.items():  # one row per session, named after the file
        recs[(os.path.basename(path)[:-6], "cart")] = s.records(NOW_MS - 60 * MIN, {})
    return live.build_frame(recs, NOW_MS, 60 * MIN)


SNAPSHOT = """\
tokensplit watch · last 60 min · 12:00:00
$0.39 · 19 model calls · coordination 39% · 3 of 4 agents active

Agent                            Spend   Rate/h  Work  Coord  State        Last
planner (cart)                   $0.15    $0.92    0%   100%  coordinating SendMessage (3 min ago)
worker (cart)                    $0.09    $0.53   39%     0%  working      Bash: pytest (2 min ago)
waiter (cart)                    $0.08    $0.49   13%     0%  stalled      Bash: gh (2 min ago)
early (cart)                     $0.07    $0.00   27%     0%  idle         Bash: pytest (47 min ago)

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
