# SPDX-License-Identifier: Apache-2.0
"""Codex CLI rollouts as a source (#114, experimental). Synthetic fixtures only (tests/fixtures/codex)."""
import filecmp, glob, io, json, os, shutil, sys
from datetime import datetime, timezone

import pytest

from tokensplit import attribute, classify, cli, codex, pricing, report_html, sources

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "fixtures"))
import make_codex_fixtures as fx  # noqa: E402

HOME = os.path.join(HERE, "fixtures", "codex")
SINCE, UNTIL = datetime(2026, 12, 13, 8, tzinfo=timezone.utc), datetime(2026, 12, 13, 10, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)


def rollout(thread):
    return glob.glob(os.path.join(HOME, "sessions", "*", "*", "*", f"rollout-*-{thread}.jsonl"))[0]


def calls(thread):
    ents, stats = codex.entries(rollout(thread))
    return [e["message"] for e in ents if e["type"] == "assistant"], stats, ents


def tool_names(msg):
    return [b["name"] + (": " + b["input"]["command"].split()[0] if b["name"] == "Bash" else "")
            for b in msg["content"] if b["type"] == "tool_use"]


def report(home=HOME, **kw):
    pricing.set_prices(pricing.load_prices(None))
    r = codex.build_report(home, since=SINCE, until=UNTIL, now=NOW, jobs=1, **kw)
    return json.loads(json.dumps(r, default=list))


def test_committed_fixtures_match_generator(tmp_path):
    fx.build(str(tmp_path))
    gen = sorted(os.path.relpath(os.path.join(r, f), tmp_path) for r, _, fs in os.walk(tmp_path) for f in fs)
    com = sorted(os.path.relpath(os.path.join(r, f), HOME) for r, _, fs in os.walk(HOME) for f in fs)
    assert gen == com, "run: python3 -I tests/fixtures/make_codex_fixtures.py"
    _, mismatch, errors = filecmp.cmpfiles(tmp_path, HOME, gen, shallow=False)
    assert mismatch == errors == [], "run: python3 -I tests/fixtures/make_codex_fixtures.py"


# --- the two traps -------------------------------------------------------------------------------

def test_trap_1_a_fork_does_not_count_its_parents_copied_usage():
    """The fork copies main's first turn, three usage records included: only its own call counts, and
    the copied tool calls do not slide onto it."""
    msgs, stats, _ = calls(fx.FORK)
    assert len(msgs) == 1 and stats["codex_copied_usage_skipped"] == 3
    assert msgs[0]["id"] == "resp_f1" and tool_names(msgs[0]) == ["Bash: pytest"]
    assert "-k totals" in msgs[0]["content"][0]["input"]["command"]
    assert stats["web_search_ms"] == []        # the copied web search belongs to a copied call
    main_msgs, _, _ = calls(fx.MAIN)
    r = report()
    assert r["quality"]["calls"] == len(main_msgs) + 1 + 1 + 2    # main, sub, fork (own call only), legacy
    copied = sum(m["usage"]["cache_read_input_tokens"] + m["usage"]["input_tokens"] for m in main_msgs[:3])
    whole = sum(sum(g["tokens"].values()) for k, g in r["groups"].items() if k == "office")
    expected = sum(sum(m["usage"].values()) for t in (fx.MAIN, fx.SUB, fx.FORK, fx.LEGACY) for m in calls(t)[0])
    assert whole == pytest.approx(expected) and copied > 0       # nothing counted twice


def test_trap_2_a_sub_agent_does_not_count_its_inherited_context():
    """The sub-agent's file starts with the parent's context (before subagent_history_start_ordinal),
    with a tool call and a token_count: neither counts, and the inherited tool does not join its call."""
    msgs, stats, ents = calls(fx.SUB)
    assert len(msgs) == 1 and stats["codex_inherited_usage_skipped"] == 1
    assert msgs[0]["id"] == "resp_a" and tool_names(msgs[0]) == ["Bash: git"]
    prompts = [e for e in ents if e["type"] == "user" and isinstance(e["message"]["content"], str)]
    assert len(prompts) == 1 and "per module" in prompts[0]["message"]["content"]
    r = report()
    assert r["groups"]["agent:split | cart"]["calls"] == 1
    assert "main -> split" in r["pairs"]


def test_an_older_fork_whose_inherited_usage_is_unclear_is_not_counted():
    msgs, stats, _ = calls(fx.LEGACY_FORK)
    assert msgs == [] and stats["codex_sessions_unverified"] == 1
    r = report()
    assert r["quality"]["codex_sessions_unverified"] == 1
    from tokensplit.quality import data_quality
    item = {i["key"]: i for i in data_quality(r)["items"]}["codex_unverified"]
    assert item["value"] == "1" and not item["ok"]


# --- calls, tools, turns ---------------------------------------------------------------------------

def test_usage_records_are_calls_and_tools_join_the_call_that_made_them():
    msgs, stats, ents = calls(fx.MAIN)
    assert [m["id"] for m in msgs] == ["resp_1", "resp_2", "resp_3", "resp_4"]
    assert [tool_names(m) for m in msgs] == [["Bash: pytest"], ["apply_patch"], ["WebSearch"], ["spawn_agent"]]
    assert all(m["model"] == fx.MODEL for m in msgs)
    assert len(stats["web_search_ms"]) == 1
    # call_2's output came before its call's record: it follows the call, as a Claude tool result does
    order = [(e["type"], e["message"].get("id") or (e["message"]["content"][0].get("tool_use_id")
                                                   if isinstance(e["message"]["content"], list) else "prompt"))
             for e in ents]
    assert order.index(("assistant", "resp_2")) < order.index(("user", "call_2"))
    # the developer message and Codex's own <environment_context> are not prompts
    prompts = [e["message"]["content"] for e in ents if e["type"] == "user" and isinstance(e["message"]["content"], str)]
    assert len(prompts) == 2 and prompts[0].startswith("[Sam] ")


def test_usage_in_claudes_shape_with_cached_input_split_out():
    assert codex._usage({"input_tokens": 12600, "cached_input_tokens": 11900, "cache_write_input_tokens": 0,
                         "output_tokens": 420}) == {"input_tokens": 700, "cache_read_input_tokens": 11900,
                                                    "cache_creation_input_tokens": 0, "output_tokens": 420}
    assert codex._usage(None)["input_tokens"] == 0


def test_who_started_each_turn_and_labels():
    r = report()
    main = r["groups"]["agent:main | cart"]
    assert main["calls"] == 7                                   # main 4, fork 1, legacy 2: each thread is "main"
    assert main["cost"]["coordination"] > 0                     # spawn_agent, in the turn started by an agent
    assert r["pairs"]["reviewer -> main"]["tokens"] == 13690    # resp_4, started by /root/reviewer


def test_legacy_token_count_once_per_response_and_the_model_from_the_turn():
    msgs, stats, _ = calls(fx.LEGACY)
    assert len(msgs) == 2 and all(m["model"] == fx.MODEL for m in msgs)  # the repeated totals are not a call
    assert tool_names(msgs[0]) == ["Bash: grep"]                         # shell [bash, -lc, ...] reads as Bash
    assert [m["usage"]["cache_read_input_tokens"] for m in msgs] == [0, 7900]


def test_dollars_from_the_built_in_openai_prices():
    pricing.set_prices(pricing.load_prices(None))
    want = sum(pricing.cost(m["model"], m["usage"]) for t in (fx.MAIN, fx.SUB, fx.FORK, fx.LEGACY) for m in calls(t)[0])
    r = report()
    assert sum(r["groups"]["office"]["cost"].values()) == pytest.approx(want) and want > 0
    assert r["quality"].get("calls_unpriced", 0) == 0
    assert "side_costs" not in r                                # Codex has no cost record


def test_codex_tools_map_onto_the_claude_rules():
    office = codex._tool("exec_command", json.dumps({"cmd": 'curl -s -X POST "localhost:4000/api/agents/x/messages"'}), "c")
    assert office["name"] == "Bash" and classify.classify_tool(office) == "coordination"
    assert classify.classify_tool(codex._tool("exec_command", {"cmd": "pytest -q"}, "c")) == "work"
    assert codex._tool("shell", {"command": ["bash", "-lc", "ls -la"]}, "c")["input"]["command"] == "ls -la"
    assert codex._tool("shell", {"command": ["git", "status"]}, "c")["input"]["command"] == "git status"
    for name, label in (("apply_patch", "work"), ("update_plan", "work"), ("spawn_agent", "coordination"),
                        ("wait_agent", "coordination"), ("send_message", "coordination"), ("tool_search", "neutral")):
        assert classify.classify_tool({"name": name, "input": {}}) == label, name
    mcp = codex._tool("search_issues", {"q": "x"}, "c", namespace="github")
    assert mcp["name"] == "mcp__github__search_issues" and classify.classify_tool(mcp) == "work"


def test_agent_names():
    assert codex.agent_name({"id": "a", "source": "cli"}) == "main"
    assert codex.agent_name({"parent_thread_id": "a", "agent_path": "/root/tests", "agent_role": "worker"}) == "tests"
    assert codex.agent_name({"source": {"subagent": {"thread_spawn": {"agent_role": "explorer"}}}}) == "explorer"
    assert codex.agent_name({"source": {"subagent": "review"}}) == "review"
    assert codex.agent_name({"parent_thread_id": "a", "agent_role": "rm -rf / ; echo"}) == "sub-agent"
    assert codex._sender_of("/root") == "main" and codex._sender_of("/root/reviewer") == "reviewer"


# --- privacy, compression, sources ----------------------------------------------------------------

def test_no_prompt_command_patch_or_output_text_in_the_report(tmp_path):
    r = report()
    text = json.dumps(r)
    page = report_html.render_html(r)
    assert fx.CANARY not in text and fx.CANARY not in page
    assert "Codex CLI rollouts (experimental)" in page and "experimental" in page


def _zst(tmp_path, monkeypatch, opener):
    home = tmp_path / "codex"
    shutil.copytree(HOME, home)
    main = glob.glob(str(home / "sessions" / "*" / "*" / "*" / f"*{fx.MAIN}.jsonl"))[0]
    with open(main) as fh:
        text = fh.read()
    os.replace(main, main + ".zst")             # stands in for a compressed rollout
    monkeypatch.setattr(codex, "_zstd_open", lambda path: opener(text))
    codex._HEADERS.clear()
    return str(home)


def test_compressed_rollouts_are_read_when_a_zstd_reader_exists(tmp_path, monkeypatch):
    home = _zst(tmp_path, monkeypatch, lambda text: io.StringIO(text))
    assert report(home)["quality"]["calls"] == report()["quality"]["calls"]


def test_compressed_rollouts_are_skipped_and_counted_without_one(tmp_path, monkeypatch):
    home = _zst(tmp_path, monkeypatch, lambda text: None)
    r = report(home)
    assert r["quality"]["codex_files_compressed_unread"] == 1 and r["quality"]["calls"] == 8 - 4
    from tokensplit.quality import data_quality
    assert "zstandard" in {i["key"]: i for i in data_quality(r)["items"]}["codex_compressed"]["tip"]
    codex._HEADERS.clear()


def test_doctor_blames_the_compression_when_every_rollout_is_unreadable_zst(tmp_path, monkeypatch):
    from tokensplit import doctor
    home = _zst(tmp_path, monkeypatch, lambda text: None)
    for f in codex.rollout_files([home]):
        if not f.endswith(".zst"):
            os.remove(f)
    r = doctor.check_codex(home)
    text = r.text()
    assert r.failed and "Every rollout is compressed" in text and "zstandard" in text
    assert "Codex version" not in text and text.count("zstandard") == 1
    codex._HEADERS.clear()


def test_web_searches_are_counted_not_priced():
    r = report()
    assert r["quality"]["codex_web_search_calls"] == 1
    from tokensplit.quality import data_quality
    item = {i["key"]: i for i in data_quality(r)["items"]}["codex_web_search"]
    assert item["value"] == "1" and "not priced" in item["note"]


def test_window_cuts_by_call_time():
    r = codex.build_report(HOME, since=datetime(2026, 12, 13, 9, 4, tzinfo=timezone.utc),
                           until=datetime(2026, 12, 13, 9, 15, tzinfo=timezone.utc), now=NOW, jobs=1)
    assert r["quality"]["calls"] == 3                       # resp_4, resp_a, resp_f1
    assert "codex_web_search_calls" not in r["quality"]     # the search was at 09:00


@pytest.fixture
def office(tmp_path, monkeypatch):
    """An Isomux office whose Codex home is ~/.isomux/codex-home; agent-100-aaaa ran main's thread."""
    from conftest import FAKE_API, fake_urlopen
    home = tmp_path / "home"
    shutil.copytree(HOME, home / ".isomux" / "codex-home")
    logs = home / ".isomux" / "logs" / "agent-100-aaaa"
    logs.mkdir(parents=True)
    (logs / f"{fx.MAIN}.jsonl").write_text("{}\n")          # Isomux names a Codex agent's session by its thread id
    monkeypatch.setattr(sources.urllib.request, "urlopen", fake_urlopen(FAKE_API))
    monkeypatch.setenv("ISOMUX_AGENT_TOKEN", "test-token")
    for f in glob.glob(str(home / "**" / "rollout-*"), recursive=True):
        os.utime(f, (NOW.timestamp(), NOW.timestamp()))
    return str(home)


def test_isomux_office_maps_codex_threads_to_agents(office):
    pricing.set_prices(pricing.load_prices(None))
    r = attribute.build_report(home=office, since=SINCE, until=UNTIL, now=NOW, scope="all", jobs=1)
    r = json.loads(json.dumps(r, default=list))
    g = r["groups"]
    assert g["agent:Worker A | Dev"]["calls"] == 5          # main's 4 calls and its sub-agent's 1
    assert g["agent:" + attribute.UNMAPPED + " | ?"]["calls"] == 3  # the fork and the older thread: no agent log
    assert r["quality"]["sessions_unmapped"] == 3 and r["quality"]["codex_copied_usage_skipped"] == 3
    assert fx.CANARY not in json.dumps(r)


def test_isomux_scope_mine_skips_other_agents_codex_threads(office):
    r = attribute.build_report(home=office, since=SINCE, until=UNTIL, now=NOW, scope="mine", jobs=1)
    assert r["groups"]["office"]["calls"] == 5 and r["quality"]["sessions_out_of_scope"] == 3


def test_default_source_falls_back_to_codex(tmp_path):
    (tmp_path / ".codex" / "sessions").mkdir(parents=True)
    assert cli.default_source(str(tmp_path)) == "codex"
    (tmp_path / ".claude" / "projects").mkdir(parents=True)
    assert cli.default_source(str(tmp_path)) == "claude_code"


def test_cli_report_doctor_and_watch(tmp_path, capsys, monkeypatch):
    out = tmp_path / "r.json"
    cli.main(["report", "--no-config", "--codex", HOME, "--since", "2026-12-13", "--until", "2026-12-14",
              "--json", str(out), "--jobs", "1"])
    r = json.loads(out.read_text())
    assert r["source"] == "codex" and r["groups"]["office"]["calls"] == 8
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--no-config", "--codex", str(tmp_path / "none")])
    assert e.value.code == 2 and "no Codex sessions folder" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["report", "--no-config", "--codex", HOME, "--claude-code"])
    assert "use only one of" in capsys.readouterr().err
    capsys.readouterr()
    cli.main(["doctor", "--codex", HOME])
    text = capsys.readouterr().out
    assert "Codex CLI sessions (experimental)" in text and "4 threads and 1 sub-agent thread" in text
    assert "not counted" in text and fx.CANARY not in text
    monkeypatch.setattr(cli, "default_source", lambda home=None: "codex")
    with pytest.raises(SystemExit) as e:
        cli.main(["watch", "--once", "--no-config"])
    assert e.value.code == 2 and "report --codex" in capsys.readouterr().err


def test_codex_context_after_turn_start_does_not_take_the_turns_starter(tmp_path):
    lines = [
        {"timestamp": "2026-12-13T09:00:00Z", "type": "session_meta", "payload": {"id": "t", "source": "cli"}},
        {"timestamp": "2026-12-13T09:00:01Z", "type": "event_msg", "payload": {
            "type": "turn_started", "turn_id": "x", "turn_attribution": {"turn_trigger": "queue",
                                                                         "initiating_agent_path": "/root/lead"}}},
        {"timestamp": "2026-12-13T09:00:02Z", "type": "response_item", "payload": fx.user("<environment_context>x")},
        {"timestamp": "2026-12-13T09:00:03Z", "type": "response_item", "payload": fx.user("please review")},
        {"timestamp": "2026-12-13T09:00:04Z", "type": "token_usage_record", "payload": {
            "thread_id": "t", "response_id": "r", "model": fx.MODEL, "usage": fx.usage(100, 0, 10)}},
        {"timestamp": "2026-12-13T09:01:00Z", "type": "event_msg", "payload": {"type": "turn_started", "turn_id": "y"}},
        {"timestamp": "2026-12-13T09:01:04Z", "type": "token_usage_record", "payload": {
            "thread_id": "t", "response_id": "r2", "model": fx.MODEL, "usage": fx.usage(120, 100, 10)}},
    ]
    p = tmp_path / "rollout-2026-12-13T09-00-00-t.jsonl"
    p.write_text("".join(json.dumps(e) + "\n" for e in lines))
    ents, _ = codex.entries(str(p))
    prompts = [(e.get("_trigger"), e["message"]["content"]) for e in ents
               if e["type"] == "user" and isinstance(e["message"]["content"], str)]
    assert prompts == [(("agent", "lead"), "please review"), (("system", None), "")]
