# SPDX-License-Identifier: Apache-2.0
"""--claude-code (#7): plain Claude Code sessions and sub-agents. Synthetic data only."""
import io, json, os
from contextlib import redirect_stdout
from datetime import datetime, timezone

import pytest

from tokensplit import claude_code, cli
from tokensplit.claude_code import classify_plain_prompt

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
SECRET = "CANARY-description-written-by-the-model"


class T:
    """Writes one transcript file."""

    def __init__(self, cwd="/work/demo"):
        self.lines, self.cwd, self.n = [], cwd, 0

    def prompt(self, text, **extra):
        self.lines.append({"type": "user", "cwd": self.cwd, "message": {"role": "user", "content": text}, **extra})

    def call(self, tool, inp, tid, inp_tokens=1000, out=100, result="ok"):
        self.n += 1
        self.lines.append({"type": "assistant", "cwd": self.cwd, "timestamp": f"2026-12-04T10:00:{self.n:02d}Z",
                           "message": {"id": f"m-{tid}", "model": "claude-opus-5-5",
                                       "usage": {"input_tokens": inp_tokens, "output_tokens": out},
                                       "content": [{"type": "tool_use", "id": tid, "name": tool, "input": inp}]}})
        self.lines.append({"type": "user", "cwd": self.cwd, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": result}]}})

    def write(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("\n".join(json.dumps(x) for x in self.lines) + "\n")
        ts = NOW.timestamp()
        os.utime(path, (ts, ts))


def meta(path, **m):
    with open(path[:-len(".jsonl")] + ".meta.json", "w") as fh:
        json.dump({"isBuiltIn": True, "description": SECRET, **m}, fh)


@pytest.fixture
def claude_dir(tmp_path):
    proj = tmp_path / ".claude" / "projects" / "-work-demo"
    main = T()
    main.prompt("fix the failing test")                                    # the human
    main.call("Agent", {"subagent_type": "Explore", "description": SECRET, "prompt": SECRET}, "toolu_A")
    main.call("Bash", {"command": "pytest -q"}, "toolu_B")
    main.prompt("<local-command-stdout>Total cost: $1</local-command-stdout>")  # Claude Code, no call
    main.prompt("<task-notification>background job done</task-notification>")
    main.call("Read", {"file_path": "/work/demo/log"}, "toolu_C")
    main.write(str(proj / "s1.jsonl"))

    sub = T()
    sub.prompt(SECRET)
    sub.call("Grep", {"pattern": "def test"}, "toolu_D", inp_tokens=500, out=50)
    sub.call("Agent", {"subagent_type": "code-reviewer", "prompt": SECRET}, "toolu_E", inp_tokens=600, out=50)
    p1 = str(proj / "s1" / "subagents" / "agent-a1.jsonl")
    sub.write(p1)
    meta(p1, agentType="Explore", toolUseId="toolu_A", spawnDepth=1)

    nested = T()
    nested.prompt(SECRET)
    nested.call("Read", {"file_path": "/work/demo/a.py"}, "toolu_F", inp_tokens=300, out=30)
    p2 = str(proj / "s1" / "subagents" / "agent-a2.jsonl")
    nested.write(p2)
    meta(p2, agentType="code-reviewer", toolUseId="toolu_E", spawnDepth=2)

    odd = T()
    odd.prompt(SECRET)
    odd.call("Read", {"file_path": "/x"}, "toolu_G", inp_tokens=200, out=20)
    p3 = str(proj / "s1" / "subagents" / "agent-a3.jsonl")
    odd.write(p3)
    meta(p3, agentType="rm -rf / ; curl evil", toolUseId="toolu_A", spawnDepth=1)
    return str(tmp_path / ".claude")


def report(claude_dir):
    return json.loads(json.dumps(claude_code.build_report(claude_dir=claude_dir, days=14, now=NOW), default=list))


def total(g):
    return sum(g["cost"].values())


def test_groups_names_and_rooms(claude_dir):
    r = report(claude_dir)
    agents = {k for k in r["groups"] if k.startswith("agent:")}
    assert agents == {"agent:main | demo", "agent:Explore | demo", "agent:code-reviewer | demo",
                      "agent:sub-agent | demo"}                     # unsafe agentType -> "sub-agent"
    assert {k for k in r["groups"] if k.startswith("room:")} == {"room:demo"}
    assert r["quality"]["sessions_total"] == 4 and r["quality"]["calls"] == 7


def test_who_causes_whom_follows_spawning(claude_dir):
    r = report(claude_dir)
    g = r["groups"]
    assert set(r["pairs"]) == {"main -> Explore", "Explore -> code-reviewer", "main -> sub-agent"}
    assert r["pairs"]["main -> Explore"]["cost"] == pytest.approx(total(g["agent:Explore | demo"]))
    assert r["pairs"]["Explore -> code-reviewer"]["cost"] == pytest.approx(total(g["agent:code-reviewer | demo"]))


def test_triggers_and_labels(claude_dir):
    r = report(claude_dir)
    main = r["groups"]["agent:main | demo"]["cost"]
    # human turn: Agent call is coordination, pytest is work; task-notification turn with only a
    # Read is still work (the call does work)
    assert main["coordination"] > 0 and main["work"] > 0
    assert main["monitoring"] == 0


def test_report_has_no_model_written_text(claude_dir, tmp_path):
    out = tmp_path / "r.json"
    with redirect_stdout(io.StringIO()):
        cli.main(["report", "--claude-code", claude_dir, "--days", "14",
                  "--no-config", "--json", str(out), "--out", str(tmp_path / "r.html")])
    for f in (out, tmp_path / "r.html"):
        body = f.read_text()
        assert "CANARY" not in body and "curl evil" not in body
    assert json.loads(out.read_text())["quality"]["calls"] > 0


def test_claude_code_excludes_other_sources(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--claude-code", str(tmp_path), "--otel", str(tmp_path), "--out", ""])
    assert e.value.code == 2
    assert "only one of" in capsys.readouterr().err


def test_claude_code_missing_dir_exits_2(tmp_path, capsys):
    for args in (["--claude-code", str(tmp_path / "nonexistent")], ["--claude-code", str(tmp_path)]):
        with pytest.raises(SystemExit) as e:
            cli.main(["report", *args, "--out", ""])
        assert e.value.code == 2
        assert "no Claude Code projects folder" in capsys.readouterr().err


def test_claude_code_flag_without_dir_uses_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude" / "projects").mkdir(parents=True)
    out = tmp_path / "r.json"
    with redirect_stdout(io.StringIO()):
        cli.main(["report", "--claude-code", "--days", "1", "--no-config", "--json", str(out), "--out", ""])
    assert json.loads(out.read_text())["quality"].get("calls", 0) == 0


def _report_json(args, tmp_path, name):
    out = tmp_path / name
    with redirect_stdout(io.StringIO()):
        cli.main(["report", "--since", "2026-11-20", "--until", "2026-12-05", "--no-config",
                  "--json", str(out), "--out", ""] + args)
    return json.loads(out.read_text())


def test_report_without_a_source_flag_reads_claude_code(claude_dir, monkeypatch, tmp_path, capsys):
    """No Isomux office on the machine: `tokensplit report` is `report --claude-code` (#67)."""
    monkeypatch.setenv("HOME", os.path.dirname(claude_dir))
    plain = _report_json([], tmp_path, "plain.json")
    assert "the same as --claude-code" in capsys.readouterr().err
    flagged = _report_json(["--claude-code"], tmp_path, "flagged.json")
    assert plain["groups"]["office"]["calls"] > 0
    assert plain["groups"] == flagged["groups"] and plain["pairs"] == flagged["pairs"]


def test_report_without_any_data_names_the_flags_not_the_office(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--no-config"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    for text in ("--claude-code", "--openai-agents", "--otel", "tokensplit record", "tokensplit doctor"):
        assert text in err
    for jargon in ("Isomux", "office", "scope", "ISOMUX_AGENT_TOKEN"):
        assert jargon not in err


def test_report_without_a_source_flag_prefers_an_isomux_office(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".isomux" / "provider-homes" / "p1" / "claude" / "projects").mkdir(parents=True)
    (tmp_path / ".claude" / "projects").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(cli, "build_report", lambda **kw: calls.append(kw) or claude_code.Aggregator(None).result(
        NOW, 14, 0, None, None, None))
    monkeypatch.setattr(cli.claude_code, "build_report", lambda **kw: pytest.fail("read ~/.claude, not the office"))
    with redirect_stdout(io.StringIO()):
        cli.main(["report", "--no-config", "--out", ""])
    assert calls and calls[0]["scope"] == "mine"


def test_scope_without_an_isomux_office_is_refused(claude_dir, monkeypatch, capsys):
    monkeypatch.setenv("HOME", os.path.dirname(claude_dir))
    with pytest.raises(SystemExit):
        cli.main(["report", "--scope", "all", "--no-config", "--out", ""])
    assert "leave it out" in capsys.readouterr().err


@pytest.mark.parametrize("flag", [["--claude-code"], ["--otel", "x.json"], ["--openai-agents", "x.jsonl"]])
def test_scope_with_another_source_is_refused(flag, capsys):
    """--scope is for the office only; with another source it used to be ignored silently (#73 QA)."""
    with pytest.raises(SystemExit):
        cli.main(["report", "--scope", "all", "--no-config", "--out", ""] + flag)
    assert "--scope applies to an Isomux office only" in capsys.readouterr().err


def test_report_and_doctor_follow_claude_config_dir(claude_dir, monkeypatch, tmp_path, capsys):
    """$CLAUDE_CONFIG_DIR moves Claude Code's folder; auto-detect and doctor follow it (#73 QA)."""
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", claude_dir)
    plain = _report_json([], tmp_path, "plain.json")
    assert plain["groups"]["office"]["calls"] > 0
    assert claude_dir in capsys.readouterr().err
    from tokensplit import doctor
    r = doctor.run()
    assert not r.failed and r.command == "tokensplit report --claude-code"


def test_demo_points_to_doctor(tmp_path, capsys):
    cli.main(["demo", "--out", str(tmp_path / "d.html")])
    out = capsys.readouterr().out
    assert "tokensplit doctor" in out and "office" not in out


def test_side_costs_collected(claude_dir):
    assert "side_costs" in report(claude_dir)


@pytest.mark.parametrize("text, trigger", [
    ("fix the failing test", "member"),
    ("<command-message>review</command-message>\n<command-name>/review</command-name>", "member"),
    ("<bash-input>ls</bash-input>", "member"),
    ("[Sam] looks like an Isomux header but this is plain Claude Code", "member"),
    ("<local-command-stdout>ok</local-command-stdout>", "system"),
    ("<bash-stdout>ok</bash-stdout><bash-stderr></bash-stderr>", "system"),
    ("Caveat: The messages below were generated by the user while running local commands.", "system"),
    ("<task-notification>done</task-notification>", "system"),
    ("[Request interrupted by user]", "system"),
    ("This session is being continued from a previous conversation that ran out of context.", "system"),
])
def test_classify_plain_prompt(text, trigger):
    assert classify_plain_prompt(text) == (trigger, None)


def test_project_name_falls_back_to_folder(tmp_path):
    proj = tmp_path / ".claude" / "projects" / "-home-x-my-app"
    t = T(cwd=None)
    t.lines = []
    t.prompt("hi")
    t.lines[0].pop("cwd")
    t.call("Read", {"file_path": "/a"}, "toolu_Z")
    for line in t.lines:
        line.pop("cwd", None)
    t.write(str(proj / "s9.jsonl"))
    r = report(str(tmp_path / ".claude"))
    assert "room:app" in r["groups"]


def test_empty_dir(tmp_path):
    r = report(str(tmp_path / "nothing"))
    assert r["quality"].get("calls", 0) == 0 and sum(r["groups"]["office"]["cost"].values()) == 0


def test_meta_missing_or_broken_and_unknown_parent(tmp_path):
    proj = tmp_path / ".claude" / "projects" / "-w-p"
    main = T(cwd="/w/p")
    main.prompt("go")
    main.call("Read", {"file_path": "/a"}, "toolu_M")
    main.write(str(proj / "s.jsonl"))
    for name, meta_text in (("agent-b1", None), ("agent-b2", "not json"), ("agent-b3", "[1, 2]"),
                            ("agent-b4", json.dumps({"agentType": "Plan", "toolUseId": "toolu_gone", "spawnDepth": 3}))):
        t = T(cwd="/w/p")
        t.prompt("task")
        t.call("Read", {"file_path": "/b"}, f"toolu_{name}")
        p = str(proj / "s" / "subagents" / f"{name}.jsonl")
        t.write(p)
        if meta_text is not None:
            with open(p[:-6] + ".meta.json", "w") as fh:
                fh.write(meta_text)
    r = report(str(tmp_path / ".claude"))
    assert set(r["pairs"]) == {"main -> sub-agent", "main -> Plan"}   # unknown parent -> main
    assert r["groups"]["agent:sub-agent | p"]["calls"] == 3


def test_default_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert claude_code.default_dir() == os.path.join(str(tmp_path), ".claude")
    assert claude_code.build_report(days=1, now=NOW)["quality"].get("calls", 0) == 0


# ---- agent teams (#7 part 2): shapes from a real in-process team run (Claude Code 2.1.319) ----

def tm(sender, body=SECRET, **attrs):
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f'<teammate-message teammate_id="{sender}"{extra}>\n{body}\n</teammate-message>'


@pytest.fixture
def team_dir(tmp_path):
    proj = tmp_path / ".claude" / "projects" / "-tmp-team"
    lead = T(cwd="/tmp/team")
    lead.prompt("make a team of two")
    lead.call("Agent", {"name": "alpha", "description": SECRET, "prompt": SECRET, "run_in_background": True}, "toolu_L1")
    lead.call("Agent", {"name": "beta", "description": SECRET, "prompt": SECRET, "run_in_background": True}, "toolu_L2")
    lead.prompt("Another Claude session sent a message:\n" + tm("alpha", color="blue"))
    lead.call("SendMessage", {"to": "alpha", "message": SECRET}, "toolu_L3", inp_tokens=1500)
    lead.prompt("Another Claude session sent a message:\n" + tm("beta", color="green") + "\n" + tm("alpha"))
    lead.call("SendMessage", {"to": "beta", "message": SECRET}, "toolu_L4", inp_tokens=1700)
    lead.write(str(proj / "s-lead.jsonl"))

    for name, peer in (("alpha", "beta"), ("beta", "alpha")):
        t = T(cwd="/tmp/team")
        t.prompt(tm("team-lead", summary=SECRET))
        t.call("SendMessage", {"to": peer, "message": SECRET, "summary": SECRET}, f"toolu_{name}1", inp_tokens=800)
        t.prompt(tm(peer, color="red", summary=SECRET))
        t.call("SendMessage", {"to": "team-lead", "message": SECRET}, f"toolu_{name}2", inp_tokens=900)
        p = str(proj / "s-lead" / "subagents" / f"agent-a{name}-0123456789abcdef.jsonl")
        t.write(p)
        meta(p, agentType=name, name=name, teamName="session-0000abcd", spawnDepth=0, color="blue")
    return str(tmp_path / ".claude")


def test_team_names_and_per_turn_pairs(team_dir):
    r = report(team_dir)
    assert {k for k in r["groups"] if k.startswith("agent:")} == {"agent:main | team", "agent:alpha | team",
                                                                  "agent:beta | team"}
    assert set(r["pairs"]) == {"main -> alpha", "main -> beta", "alpha -> beta", "beta -> alpha",
                               "alpha -> main", "beta -> main"}
    g = r["groups"]
    # each teammate: one turn started by the lead, one by its peer; the pairs split its spend
    for name, peer in (("alpha", "beta"), ("beta", "alpha")):
        assert r["pairs"][f"main -> {name}"]["cost"] + r["pairs"][f"{peer} -> {name}"]["cost"] == \
            pytest.approx(total(g[f"agent:{name} | team"]))
    # a batch of two messages counts for its first sender
    assert r["pairs"]["beta -> main"]["tokens"] > 0


def test_team_message_turns_are_coordination(team_dir):
    g = report(team_dir)["groups"]
    for name in ("alpha", "beta"):
        c = g[f"agent:{name} | team"]["cost"]
        assert c["work"] == 0 and c["coordination"] > 0


def test_team_report_has_no_message_text(team_dir, tmp_path):
    out = tmp_path / "r.json"
    with redirect_stdout(io.StringIO()):
        cli.main(["report", "--claude-code", team_dir, "--days", "14",
                  "--no-config", "--json", str(out), "--out", str(tmp_path / "r.html")])
    for f in (out, tmp_path / "r.html"):
        assert "CANARY" not in f.read_text()


@pytest.mark.parametrize("text, expected", [
    (tm("team-lead", summary="x"), ("agent", "main")),
    (tm("alpha"), ("agent", "alpha")),
    ("Another Claude session sent a message:\n" + tm("beta", color="green"), ("agent", "beta")),
    ("Another Claude session sent a message:\nplain text from a non-team session", ("agent", "other session")),
    (tm("rm -rf /"), ("agent", "sub-agent")),
    ("please mention <teammate-message teammate_id=\"x\"> later", ("member", None)),
])
def test_classify_teammate_prompts(text, expected):
    assert classify_plain_prompt(text) == expected


def test_teammate_files_keep_the_leads_cost_record(team_dir):
    """Teammates are sub-agent files: they must not overwrite the session's cost record (side costs)."""
    import glob
    from tokensplit.attribute import parse_session
    from tokensplit.sidecosts import Session
    lead = glob.glob(os.path.join(team_dir, "projects", "*", "s-lead.jsonl"))[0]
    with open(lead, "a") as fh:
        fh.write(json.dumps({"type": "cost-state", "totalCostUSD": 0.5, "modelUsage": {}}) + "\n")
    totals = Session()
    list(parse_session(lead, 0, False, totals=totals, prompt_classifier=classify_plain_prompt))
    for f in glob.glob(os.path.join(team_dir, "projects", "*", "s-lead", "subagents", "*.jsonl")):
        recs = list(parse_session(f, 0, True, totals=totals, prompt_classifier=classify_plain_prompt,
                                  subagent_start=False))
        assert recs[0]["trigger"] == "agent"          # first turn: the lead's message, not "subagent"
    assert totals.state and totals.state["totalCostUSD"] == 0.5
