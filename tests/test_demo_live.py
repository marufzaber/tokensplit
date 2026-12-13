# SPDX-License-Identifier: Apache-2.0
"""tokensplit demo --live (#105): a made-up team that keeps working, read by watch and check."""
import glob, json, os
from datetime import datetime, timedelta, timezone

import pytest

from tokensplit import claude_code, cli, demo_live, live
from tokensplit.attribute import parse_session

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def ms(dt):
    return int(dt.timestamp() * 1000)


def files(root):
    return sorted(glob.glob(os.path.join(root, "projects", "*", "*.jsonl")) +
                  glob.glob(os.path.join(root, "projects", "*", "*", "subagents", "*.jsonl")))


def test_transcripts_parse_like_claude_code(tmp_path):
    demo_live.LiveOffice(str(tmp_path), NOW)
    fs = files(str(tmp_path))
    assert len(fs) == 5
    for f in fs:
        recs = list(parse_session(f, 0, "subagents" in f, prompt_classifier=claude_code.classify_plain_prompt))
        assert recs and all(ms(NOW - timedelta(minutes=21)) <= r["ts"] <= ms(NOW + timedelta(minutes=1))
                            for r in recs)
    r = claude_code.build_report(claude_dir=str(tmp_path), days=1, now=NOW + timedelta(minutes=1))
    agents = {k.split(" | ")[0][len("agent:"):] for k in r["groups"] if k.startswith("agent:")}
    assert agents == {"main", "Worker 1", "Worker 2", "Worker 3", "Reviewer"}
    assert r["pairs"].get("main -> Worker 1", {}).get("cost", 0) > 0  # teammates are started by the lead


def frame(w, now):
    for f in files(w.claude_dir):  # watch skips files not written within the window of its "now"
        os.utime(f, (now.timestamp(), now.timestamp()))
    fr = w.tick(ms(now))
    return fr, {r["agent"]: r["state"] for r in fr["rows"]}


def test_watch_sees_new_calls_and_every_state(tmp_path):
    office = demo_live.LiveOffice(str(tmp_path), NOW)
    w = live.Watch("claude_code", minutes=60, claude_dir=str(tmp_path))
    first, states = frame(w, NOW)
    assert states == {"main": "coordinating", "Worker 1": "working", "Worker 2": "working",
                      "Worker 3": "stalled", "Reviewer": "idle"}
    assert first["stalls"] and first["stalls"][0]["agent"] == "Worker 3"
    later = NOW + timedelta(minutes=2)
    office.step(later)
    second, states = frame(w, later)
    assert second["office"]["calls"] > first["office"]["calls"]
    assert states["Reviewer"] == "working" and states["Worker 3"] == "stalled"  # back from its break


def test_check_finds_the_designed_overs(tmp_path, capsys, monkeypatch):
    demo_live.LiveOffice(str(tmp_path), datetime.now(timezone.utc))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        cli.main(["check", "--claude-code", str(tmp_path), "--config", str(tmp_path / "tokensplit.json"),
                  "--hours", "1"])
    out = capsys.readouterr().out
    assert e.value.code == 2
    assert "OVER agent main: coordination" in out and "OVER agent Worker 3" in out and "stalled" in out


def test_cli_live_prints_the_commands_and_stops(tmp_path, capsys, monkeypatch):
    clock = [datetime.now(timezone.utc)]

    def fake_sleep(s):
        clock[0] += timedelta(seconds=s)
    monkeypatch.setattr(demo_live.time, "sleep", fake_sleep)
    monkeypatch.setattr(demo_live, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: clock[0])}))
    root = tmp_path / "live"
    cli.main(["demo", "--live", "--minutes", "1", "--dir", str(root)])
    out = capsys.readouterr().out
    assert f"tokensplit watch --claude-code {root} --every 5" in out
    assert f"tokensplit check --claude-code {root} --config {root / 'tokensplit.json'} --hours 1" in out
    assert out.rstrip().endswith("stopped.")
    assert json.loads((root / "tokensplit.json").read_text())["budget"]["stalls"] is True
    with pytest.raises(SystemExit):           # never writes over an existing office
        cli.main(["demo", "--live", "--dir", str(root)])
