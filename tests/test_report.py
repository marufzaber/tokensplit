# SPDX-License-Identifier: Apache-2.0
"""End to end on the fixture office: session mapping, sub-agents, housekeeping, pairs,
data quality, the HTML report, and that no conversation text leaks into either report."""
import json, os

import pytest

from conftest import FAKE_API, OFFICE, TS as ts, fake_urlopen

JACK, MARY, OLD = "agent:Worker A | Dev", "agent:Worker B | Dev (killed)", "agent:Worker C | ?"
HOUSE = "agent:Isomux chat summaries | Isomux housekeeping"
UNMAPPED = "agent:Unmapped (scripts, schedules, deleted agents) | ?"


@pytest.fixture
def report(tmp_path, monkeypatch):
    return ts.run_profile(monkeypatch, tmp_path / "report.json")


def calls(g):
    return g["calls"]


def test_groups_and_session_mapping(report):
    g = report["groups"]
    assert set(g) == {"office", "room:Dev", "room:Dev (killed)", "room:?", "room:Isomux housekeeping",
                      JACK, MARY, OLD, HOUSE, UNMAPPED}
    assert calls(g[JACK]) == 8 + 2 + 4 + 8 + 3      # triggers, reply-only, mixed, member routes, monitoring
    # stall, waste, dup, carry, skill, pricing, retry, near-retry, reread, web, not-waste
    assert calls(g[MARY]) == 6 + 7 + 2 + 3 + 3 + 3 + 3 + 8 + 12 + 6 + 7
    assert calls(g[OLD]) == 1 + 2 + 1                # parent + its sub-agent file + checklist
    assert calls(g[HOUSE]) == 1 and calls(g[UNMAPPED]) == 1
    assert calls(g["office"]) == sum(calls(v) for k, v in g.items() if k.startswith("agent:"))
    assert calls(g["office"]) == sum(calls(v) for k, v in g.items() if k.startswith("room:"))
    for b in ts.BUCKETS:
        assert g["office"]["cost"][b] == pytest.approx(sum(v["cost"][b] for k, v in g.items() if k.startswith("agent:")))


def test_data_quality(report):
    assert report["quality"] == {"sessions_total": 21, "sessions_unmapped": 2, "calls": 91, "calls_unpriced": 1,
                                 "sessions_housekeeping": 1, "unpriced_models": {"gpt-unknown": 1}}
    assert report["days"] == 100000


def test_side_costs_from_claude_code_records(report):
    """s-carry-base's record = its calls + $0.50 (10 web searches); s-polling-stall's is incomplete;
    the other sessions with calls have no record, so they are unverified too."""
    sc = report["side_costs"]
    assert sc["sessions"] == 1 and sc["sessions_unverified"] == 19
    assert sc["cost"] == pytest.approx(0.5)
    assert sc["web_search"] == pytest.approx(0.10)
    assert sc["helper_calls"] == pytest.approx(0.40)
    # outside the buckets: the office bucket total does not include it
    assert "side_costs" not in report["groups"]["office"]["cost"]


def test_housekeeping_session_is_all_monitoring(report):
    h = report["groups"][HOUSE]
    assert sum(h["tokens"].values()) == h["tokens"]["monitoring"] > 0
    assert sum(h["cost"].values()) == h["cost"]["monitoring"] > 0


def test_who_causes_whom(report):
    p = report["pairs"]
    assert set(p) >= {"Worker A -> Worker A", "Worker A -> Worker B"}
    assert p["Worker A -> Worker B"]["tokens"] == 2050 + 510       # the two calls after the agent prompt
    assert p["Worker A -> Worker A"]["tokens"] == 1100 * 3          # triggers turn 2 + reply-only x2


def test_who_causes_whom_includes_checklist_message(report):
    assert "Worker A -> Worker C" in report["pairs"]


def test_since_window_excludes_old_calls(tmp_path, monkeypatch):
    r = ts.run_profile(monkeypatch, tmp_path / "r.json", days=1)
    assert r["quality"].get("calls", 0) == 0


def test_old_files_skipped_by_mtime(tmp_path, monkeypatch):
    import shutil
    office = tmp_path / "office"
    shutil.copytree(OFFICE, office)
    for root, _, files in os.walk(office):
        for f in files:
            os.utime(os.path.join(root, f), (0, 0))
    r = ts.run_profile(monkeypatch, tmp_path / "r.json", days=1, office=str(office))
    assert r["quality"] == {"sessions_housekeeping": 0}
    assert "stall_clusters" not in r


def test_load_agents_live_killed_and_auth(monkeypatch):
    seen = []
    monkeypatch.setattr(ts.module.urllib.request, "urlopen", fake_urlopen(FAKE_API, seen))
    a = ts.load_agents("tok")
    assert a == {"agent-100-aaaa": {"name": "Worker A", "room": "Dev", "room_id": "r-1"},
                 "agent-200-bbbb": {"name": "Worker B", "room": "Dev (killed)", "room_id": "r-1"}}
    assert all(h == "Bearer tok" for _, h in seen)


def test_load_agents_pages_killed_list(monkeypatch):
    page1 = [{"id": f"agent-{i}", "name": f"A{i}", "killedAt": 1000 - i} for i in range(500)]
    routes = {"/agents?back=1": [],
              "/agents?killed=1&limit=500": page1,
              "/agents?killed=1&limit=500&before=501": [{"id": "agent-x", "name": "X", "killedAt": 1}]}
    monkeypatch.setattr(ts.module.urllib.request, "urlopen", fake_urlopen(routes))
    a = ts.load_agents("tok")
    assert len(a) == 501 and a["agent-x"]["room"] == "? (killed)"


def test_load_agents_killed_room_fields(monkeypatch):
    """Removed agents: lastRoomName (#21), else roomName (older servers), else '?'."""
    routes = {"/agents?back=1": [],
              "/agents?killed=1&limit=500": [
                  {"id": "a-1", "name": "New", "lastRoomName": "Ops", "roomName": None, "killedAt": 3},
                  {"id": "a-2", "name": "Old", "roomName": "Lab", "killedAt": 2},
                  {"id": "a-3", "name": "None", "lastRoomName": None, "killedAt": 1}]}
    monkeypatch.setattr(ts.module.urllib.request, "urlopen", fake_urlopen(routes))
    a = ts.load_agents("tok")
    assert [a[i]["room"] for i in ("a-1", "a-2", "a-3")] == ["Ops (killed)", "Lab (killed)", "? (killed)"]


def test_load_agents_api_down_warns(monkeypatch, capsys):
    monkeypatch.setattr(ts.module.urllib.request, "urlopen", fake_urlopen({}))
    assert ts.load_agents("tok") == {}
    assert "office API unavailable" in capsys.readouterr().err


def test_session_map_names_unknown_agents_from_logs(monkeypatch):
    monkeypatch.setattr(ts.module, "ISOMUX_LOGS", os.path.join(OFFICE, "logs"))
    agents = {"agent-100-aaaa": {"name": "Worker A", "room": "Dev"}}
    m = ts.session_map(agents)
    assert m["s-triggers"] == "agent-100-aaaa"        # from a log file name
    assert m["s-waste"] == "agent-200-bbbb"           # from sessions.json
    assert m["s-parent"] == "agent-300-cccc"
    assert agents["agent-300-cccc"] == {"name": "Worker C", "room": "?"}


# ---- HTML report -------------------------------------------------------------------

def test_html_report_renders(tmp_path, monkeypatch):
    ts.run_profile(monkeypatch, tmp_path / "report.json")
    ts.render(tmp_path / "report.json", tmp_path / "report.html")
    html = (tmp_path / "report.html").read_text()
    assert html.startswith("<!doctype html>")
    assert "Worker A | Dev" in html and "Worker B" in html
    # data-quality box at the top, with its gaps next to the score
    assert html.index('<div class="dq"><b>Data quality: ') < html.index("<h3>Top findings</h3>")
    assert "<td>Sessions read</td><td class=n>21</td>" in html
    assert "<td>Calls with no price</td><td class=n>1 of 91 (1.1%): gpt-unknown</td>" in html


def test_html_report_renders_for_any_office(tmp_path, monkeypatch):
    """Findings come from rules over the report data (#4): no agent names in the code."""
    from tokensplit.findings import findings
    report = ts.run_profile(monkeypatch, tmp_path / "report.json")
    ts.render(tmp_path / "report.json", tmp_path / "report.html")
    html = (tmp_path / "report.html").read_text()
    found = findings(report)
    assert found, "the fixture office should produce findings"
    top = html[html.index("<h3>Top findings</h3>"):html.index("</ol>")]
    import html as h
    assert top.count("<li>") == len(found)
    for f in found:  # every finding in the report is a rule's text, nothing else
        assert f"<li>{h.escape(f['text'])}</li>" in top


def test_html_report_with_no_findings(tmp_path, monkeypatch):
    report = ts.run_profile(monkeypatch, tmp_path / "report.json")
    report["pairs"] = {}
    for k, g in report["groups"].items():
        g["cost"] = {b: (1.0 if b == "work" else 0.0) for b in ts.BUCKETS}
    from tokensplit.report_html import render_html
    assert "Nothing stands out" in render_html(report)


def fixture_texts():
    """Every free-text string and tool input in the fixture transcripts."""
    import glob
    out = set()
    for f in glob.glob(os.path.join(OFFICE, "provider-homes", "**", "*.jsonl"), recursive=True):
        for line in open(f):
            e = json.loads(line)
            if "message" not in e:
                continue  # cost records (#3): numbers only
            c = e["message"]["content"]
            if isinstance(c, str):
                out.add(c)
                continue
            for b in c:
                if b.get("type") == "text":
                    out.add(b["text"])
                elif b.get("type") == "tool_result":
                    out.add(b["content"])
                elif b.get("type") == "tool_use":
                    out.update(v for v in b["input"].values() if isinstance(v, str))
    return {t for t in out if len(t) >= 6}


def test_reports_never_contain_conversation_text(tmp_path, monkeypatch):
    ts.run_profile(monkeypatch, tmp_path / "report.json")
    ts.render(tmp_path / "report.json", tmp_path / "report.html")
    for name in ["report.json", "report.html"]:
        body = (tmp_path / name).read_text()
        assert "CANARY" not in body, name
        leaked = [t for t in fixture_texts() if t in body]
        assert leaked == [], (name, leaked[:5])


# ---- CLI ---------------------------------------------------------------------------

def test_cli_report_writes_json_and_html(tmp_path, monkeypatch):
    ts.run_profile(monkeypatch, tmp_path / "warmup.json")        # sets up the fixture office patches
    from tokensplit import cli
    cli.main(["report", "--scope", "all", "--days", "100000", "--no-config", "--json", str(tmp_path / "r.json"),
              "--out", str(tmp_path / "r.html")])
    assert json.load(open(tmp_path / "r.json"))["quality"]["calls"] == 91
    assert "Data quality: " in (tmp_path / "r.html").read_text()


def test_python_m_tokensplit_render(tmp_path, monkeypatch):
    import runpy, sys
    ts.run_profile(monkeypatch, tmp_path / "report.json")
    monkeypatch.setattr(sys, "argv", ["tokensplit", "render", str(tmp_path / "report.json"), str(tmp_path / "o.html")])
    runpy.run_module("tokensplit", run_name="__main__")
    assert "Worker A" in (tmp_path / "o.html").read_text()


# ---- --scope (#19) -----------------------------------------------------------------

def test_scope_mine_keeps_only_api_agents_and_skips_others_unread(tmp_path, monkeypatch):
    from tokensplit import attribute
    opened = []
    real_read, real_info = attribute.read_entries, attribute.unmapped_info
    monkeypatch.setattr(attribute, "read_entries", lambda p, *a: opened.append(os.path.basename(p)) or real_read(p, *a))
    monkeypatch.setattr(attribute, "unmapped_info", lambda p: opened.append("unmapped_info") or real_info(p))
    import builtins
    real_open = builtins.open
    logs_opened = []
    def spy_open(p, *args, **kw):
        if "/logs/" in str(p):
            logs_opened.append(str(p))
        return real_open(p, *args, **kw)
    monkeypatch.setattr(builtins, "open", spy_open)
    r = ts.run_profile(monkeypatch, tmp_path / "r.json", args=["--scope", "mine"])
    agents = {k for k in r["groups"] if k.startswith("agent:")}
    assert agents == {JACK, MARY}                       # live + killed agents from the office API
    q = r["quality"]
    # skipped: Worker C's 3 files (parent, sub-agent, checklist), housekeeping, unmapped
    # in scope: 12 sessions on main, plus s-waste-near, s-reread, s-web, s-waste-exempt (#7)
    assert q["sessions_out_of_scope"] == 5 and q["sessions_total"] == 16
    assert "sessions_unmapped" not in q
    assert "unmapped_info" not in opened
    assert not any(n in opened for n in ("s-parent.jsonl", "agent-a1.jsonl", "s-agent-checklist.jsonl",
                                         "s-housekeeping.jsonl", "s-unmapped.jsonl"))
    assert all(not k.startswith("Worker C") and "-> Worker C" not in k for k in r["pairs"])
    assert logs_opened and not any("agent-300-cccc" in p for p in logs_opened)  # Worker C's log folder unread


def test_scope_all_has_no_out_of_scope_count(report):
    assert "sessions_out_of_scope" not in report["quality"]


def test_scope_mine_without_office_api_fails_closed(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        ts.run_profile(monkeypatch, tmp_path / "r.json", routes={}, args=["--scope", "mine"])
    assert e.value.code == 2
    assert "--scope all" in capsys.readouterr().err
    assert not (tmp_path / "r.json").exists()


def test_scope_default_is_mine():
    from tokensplit import cli
    seen = {}
    def fake(a, ap):
        seen["scope"] = a.scope
    orig = cli.cmd_report
    try:
        cli.cmd_report = fake
        cli.main(["report"])
    finally:
        cli.cmd_report = orig
    # unset: an office report uses "mine" (test_report_without_a_source_flag_prefers_an_isomux_office),
    # and --scope given without an office is refused (#67)
    assert seen["scope"] is None


def test_scope_shown_in_quality_box(tmp_path, monkeypatch):
    from tokensplit.quality import data_quality, html_box
    r = ts.run_profile(monkeypatch, tmp_path / "r.json", args=["--scope", "mine"])
    h = html_box(data_quality(r))
    assert "Sessions outside your scope (skipped unread)</td><td class=n>5</td>" in h
    assert "--scope all" in h
    assert 'counted under &quot;outside your scope&quot;' in h  # unmapped row explains its 0


def test_build_report_rejects_unknown_scope():
    from tokensplit import attribute
    with pytest.raises(attribute.ScopeError):
        attribute.build_report(agents={}, scope="everyone")


def test_report_prints_only_the_files_it_wrote(tmp_path, monkeypatch, capsys):
    # #50: no Python dict on stdout; the counts are in the data-quality box and the JSON
    js, page = tmp_path / "r.json", tmp_path / "r.html"
    ts.run_profile(monkeypatch, js, args=["--out", str(page)])
    assert capsys.readouterr().out == f"wrote {js}\nwrote {page}\n"
