# SPDX-License-Identifier: Apache-2.0
"""OpenCode sessions as a source (#118, experimental). Synthetic databases only, built by
tests/fixtures/opencode/make_opencode_fixtures.py in a temporary folder."""
import collections, contextlib, json, os, shutil, sqlite3, sys
from datetime import datetime, timezone

import pytest

from tokensplit import attribute, classify, cli, opencode, pricing, report_html, sources
from tokensplit.quality import data_quality

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "fixtures", "opencode"))
import make_opencode_fixtures as fx  # noqa: E402

SINCE, UNTIL = datetime(2026, 12, 13, 8, tzinfo=timezone.utc), datetime(2026, 12, 13, 10, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    return fx.build(str(tmp_path_factory.mktemp("opencode")))


@pytest.fixture
def data(built, tmp_path):
    """A fresh copy of the databases, for a test that may look at the folder."""
    d = tmp_path / "opencode"
    shutil.copytree(built, d)
    return str(d)


def report(path, **kw):
    pricing.set_prices(pricing.load_prices(None))
    r = opencode.build_report(path, since=SINCE, until=UNTIL, now=NOW, jobs=1, **kw)
    return json.loads(json.dumps(r, default=list))


def session_entries(path, sid):
    with opencode.Snapshot() as snap:
        found = {s["id"]: (db, s) for db, s, _ in opencode.collect(opencode.find_dbs(path), snap, 0,
                                                                     collections.Counter())}
        db, s = found[sid]
        return opencode.entries(opencode.job_path(db, s))


def calls(path, sid):
    ents, stats = session_entries(path, sid)
    return [e["message"] for e in ents if e["type"] == "assistant"], stats, ents


def tool_names(msg):
    return [b["name"] + (": " + b["input"]["command"].split()[0] if b["name"] == "Bash" else "")
            for b in msg["content"] if b["type"] == "tool_use"]


def folder_state(path):
    """Every file next to the databases, with its bytes and modification time."""
    out = {}
    for f in sorted(os.listdir(path)):
        p = os.path.join(path, f)
        with open(p, "rb") as fh:
            out[f] = (fh.read(), os.stat(p).st_mtime_ns)
    return out


# --- calls, tools, turns (2.x) ---------------------------------------------------------------------

def test_each_assistant_row_is_a_call_with_its_tools(built):
    msgs, stats, ents = calls(built, fx.MAIN)
    assert [tool_names(m) for m in msgs] == [["Bash: pytest"], ["Read"], ["Read"], ["Edit"], ["Bash: pytest"], [],
                                            ["Task"], [], []]
    assert all(m["model"] == fx.SONNET for m in msgs) and stats == {}
    # the edit call's content is in session_part (OpenCode's withParts): its tool and text join the call
    edit = msgs[3]["content"]
    assert edit[0]["name"] == "Edit" and edit[1] == {"type": "text", "text": "", "_chars": len(f"Editing. {fx.CANARY}")}
    # each tool result follows its call
    order = [e["message"]["id"] if e["type"] == "assistant" else
             (e["message"]["content"][0]["tool_use_id"] if isinstance(e["message"]["content"], list) else "prompt")
             for e in ents]
    assert order.index("msg_ses_main_04") < order.index("call_4") < order.index("msg_ses_main_05")


def test_usage_in_claudes_shape():
    assert opencode.usage(40, 380, 20, 12000, 420) == {"input_tokens": 40, "cache_read_input_tokens": 12000,
                                                       "cache_creation_input_tokens": 420, "output_tokens": 400}
    assert opencode.usage(None, "x", None, None, None)["output_tokens"] == 0


def test_turns_who_started_them(built):
    _, _, ents = calls(built, fx.MAIN)
    prompts = [(e.get("_trigger"), e["message"]["content"][:8]) for e in ents
               if e["type"] == "user" and isinstance(e["message"]["content"], str)]
    # the member, another agent (an Isomux header), then OpenCode itself after idle (a system notice)
    assert prompts == [(None, "[Sam] Fi"), (None, "\"Reviewe"), (("system", None), "")]


def test_compaction_is_a_call_and_errors_without_usage_are_not(built, tmp_path):
    msgs, _, _ = calls(built, fx.MAIN)
    assert msgs[-1]["id"] == "msg_ses_main_13" and msgs[-1]["usage"]["input_tokens"] == 13200
    db = str(tmp_path / "e.db")
    shutil.copy(os.path.join(built, "opencode-v2.db"), db)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO session_message VALUES ('msg_err', ?, 'assistant', 99, ?, ?, ?)",
                (fx.MAIN, fx.t(11), fx.t(11), json.dumps({"agent": "build", "content": [], "error": {"type": "api"},
                                                          "time": {"created": fx.t(11)}})))
    con.execute("INSERT INTO session_message VALUES ('msg_bad', ?, 'assistant', 100, ?, ?, 'not json')",
                (fx.MAIN, fx.t(11), fx.t(11)))
    con.commit()
    con.close()
    assert len(calls(db, fx.MAIN)[0]) == len(msgs)        # neither the failed step nor the unreadable row


def test_trap_a_fork_does_not_count_its_parents_copied_rows(built):
    msgs, stats, ents = calls(built, fx.FORK)
    assert [m["id"] for m in msgs] == ["msg_ses_fork_04"] and stats["opencode_copied_calls_skipped"] == 2
    assert tool_names(msgs[0]) == ["Bash: pytest"]
    assert not any(e["type"] == "user" and isinstance(e["message"]["content"], list) and
                   e["message"]["content"][0]["tool_use_id"] in ("call_1", "call_2") for e in ents)
    r = report(built)
    assert r["quality"]["opencode_copied_calls_skipped"] == 2
    item = {i["key"]: i for i in data_quality(r)["items"]}["opencode_forks"]
    assert item["value"] == "2" and item["ok"]


def test_waste_rules_work_on_digests(built):
    """The repeated read (same path, same result, nothing changed) is waste, from opaque ids alone."""
    r = report(built)
    assert r["groups"]["agent:main | cart"]["cost"]["waste"] > 0
    msgs, _, _ = calls(built, fx.MAIN)
    assert msgs[1]["content"][0]["input"] == msgs[2]["content"][0]["input"]       # the same path, as an id
    assert msgs[1]["content"][0]["input"] != msgs[3]["content"][0]["input"]


# --- 1.x ------------------------------------------------------------------------------------------

def test_1x_one_call_per_step_finish(built):
    msgs, _, ents = calls(built, fx.OLD)
    assert [m["id"] for m in msgs] == ["msg_o2:1", "msg_o2:2"]
    assert [tool_names(m) for m in msgs] == [["Bash: grep"], []]
    assert [m["usage"]["cache_read_input_tokens"] for m in msgs] == [0, 8000]
    prompts = [e["message"]["content"] for e in ents if e["type"] == "user" and isinstance(e["message"]["content"], str)]
    assert prompts == [f"[Sam] Add the discount rule. {fx.CANARY}"]   # the ignored text part is not the prompt
    msgs, _, _ = calls(built, fx.OLDCHILD)
    assert tool_names(msgs[0]) == ["Glob"]


def test_a_session_in_both_shapes_counts_once_from_2x(built):
    r = report(built)
    assert r["quality"]["sessions_total"] == 5 and r["quality"]["calls"] == 9 + 1 + 1 + 2 + 1
    assert all(m["usage"]["input_tokens"] != 99999 for m in calls(built, fx.MAIN)[0])


# --- the report -----------------------------------------------------------------------------------

def test_report_groups_pairs_and_dollars(built):
    r = report(built)
    g = r["groups"]
    assert g["agent:main | cart"]["calls"] == 10            # main 9 and the fork's own 1: each root is "main"
    assert g["agent:general | cart"]["calls"] == 1 and g["agent:explore | shop"]["calls"] == 1
    assert g["agent:main | cart"]["cost"]["coordination"] > 0     # the subagent call
    assert g["agent:main | cart"]["cost"]["monitoring"] > 0       # the turn OpenCode started itself
    assert set(r["pairs"]) == {"main -> general", "main -> explore"}
    assert r["quality"].get("calls_unpriced", 0) == 0 and sum(g["office"]["cost"].values()) > 0
    assert r["source"] == "opencode" and "side_costs" not in r


def test_window_cuts_by_call_time(built):
    r = opencode.build_report(built, since=datetime(2026, 12, 13, 9, 4, tzinfo=timezone.utc),
                              until=datetime(2026, 12, 13, 9, 25, tzinfo=timezone.utc), now=NOW, jobs=1)
    assert r["quality"]["calls"] == 1 + 2 + 1 + 1          # main's subagent call and the 09:10 pair, child, fork


def test_tools_map_onto_the_claude_rules():
    def block(name, **row):
        base = {"id": "c", "name": name, "status": "completed", "ts": None, "command": "x", "read": (1, 0, None, None),
                "url": 1, "query": 1, "in_len": 5, "in_rank": 1, "out_len": 3, "out_rank": 1, "error": None}
        return opencode._tool_block("s", dict(base, **row), 1)[0]
    office = block("shell", command='curl -s -X POST "localhost:4000/api/agents/x/messages"')
    assert office["name"] == "Bash" and classify.classify_tool(office) == "coordination"
    assert classify.classify_tool(block("bash", command="pytest -q")) == "work"
    for name, label in (("subagent", "coordination"), ("task", "coordination"), ("edit", "work"), ("patch", "work"),
                        ("read", "work"), ("websearch", "work"), ("list", "work"), ("skill", "neutral"),
                        ("question", "neutral")):
        assert classify.classify_tool(block(name)) == label, name
    assert block("read", read=(3, 1, 10, None))["input"]["file_path"].endswith(".log")   # a growing file
    assert block("read", read=(3, 0, 10, 20))["input"]["offset"] == 10


def test_names():
    assert opencode.name_of("general", "sub-agent") == "general"
    assert opencode.name_of("rm -rf / ; echo", "sub-agent") == "sub-agent"
    assert opencode.project_name({"directory": "/work/cart/"}) == "cart"


# --- read-only, never touching OpenCode's folder (condition 1) -------------------------------------

def test_a_wal_database_with_nothing_in_its_wal_is_read_in_place_untouched(data):
    """OpenCode closed: no -wal, no -shm. A plain mode=ro open would create both; an immutable one
    opens nothing but the database, and changes no file, not even a modification time."""
    db = os.path.join(data, "opencode-v2.db")
    assert opencode._wal(db) and not os.path.exists(db + "-wal")
    before = folder_state(data)
    with opencode.Snapshot() as snap:
        assert snap.open(db) == (db, opencode.IMMUTABLE) and snap.tmp is None
    assert report(data)["quality"]["calls"] == 14
    assert folder_state(data) == before


def test_rows_still_in_the_wal_are_read_from_a_copy_and_the_folder_is_untouched(data):
    """OpenCode running: its newest rows are only in the -wal. The database and its -wal are copied,
    the copy is read (the new rows included) and deleted; OpenCode's files keep every byte and time."""
    db = os.path.join(data, "opencode-v2.db")
    writer = sqlite3.connect(db)                            # stands in for a running OpenCode
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("INSERT INTO session_v2 (id, project_id, slug, directory, version, time_created, time_updated) "
                   "VALUES ('ses_new', 'prj_1', 'n', '/work/cart', '2.2.5', ?, ?)", (fx.t(40), fx.t(41)))
    writer.execute("INSERT INTO session_message VALUES ('msg_new', 'ses_new', 'assistant', 0, ?, ?, ?)",
                   (fx.t(40), fx.t(40), json.dumps(fx.assistant("build", fx.SONNET, fx.t(40), fx.tokens(100, 10), []))))
    writer.commit()
    try:
        assert os.path.getsize(db + "-wal") > 0
        before = folder_state(data)
        with opencode.Snapshot() as snap:
            path, mode = snap.open(db)
            assert mode == opencode.COPY and not path.startswith(data) and os.path.exists(path + "-wal")
            tmp = snap.tmp
        assert not os.path.exists(tmp)                      # the copy is deleted
        assert report(data)["quality"]["calls"] == 14 + 1   # the row only the -wal holds
        assert folder_state(data) == before
    finally:
        writer.close()


def test_a_database_that_changes_while_it_is_copied_is_copied_again(data, monkeypatch):
    """A checkpoint between copying the database and its -wal would pair files from two moments: when
    either changed during the copy, it is copied once more."""
    db = os.path.join(data, "opencode-v2.db")
    writer = sqlite3.connect(db)
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("INSERT INTO session_v2 (id, project_id, slug, directory, version, time_created, time_updated) "
                   "VALUES ('ses_new', 'prj_1', 'n', '/work/cart', '2.2.5', ?, ?)", (fx.t(40), fx.t(41)))
    writer.commit()
    real, copied = shutil.copyfile, []

    def copyfile(src, dst):
        copied.append(os.path.basename(src))
        out = real(src, dst)
        if len(copied) == 1:                                # OpenCode checkpoints during the first copy
            writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return out
    monkeypatch.setattr(opencode.shutil, "copyfile", copyfile)
    try:
        with opencode.Snapshot() as snap:
            path, mode = snap.open(db)
            assert mode == opencode.COPY and snap.recopies == 1
            assert copied[:2] == ["opencode-v2.db", "opencode-v2.db-wal"] and copied[2] == "opencode-v2.db"
            with contextlib.closing(opencode.connect(path, mode)) as con:
                assert con.execute("SELECT count(*) FROM session_v2").fetchone()[0] == 4   # the new row too
    finally:
        writer.close()


def test_a_database_that_changes_during_every_copy_is_not_read(data, monkeypatch, capsys):
    """OpenCode writing all the time: after COPY_TRIES copies that never settle, the database is not
    read (rows from two moments could look whole); it is counted, and doctor says to try again."""
    db = os.path.join(data, "opencode-v2.db")
    writer = sqlite3.connect(db)
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("INSERT INTO session_v2 (id, project_id, slug, directory, version, time_created, time_updated) "
                   "VALUES ('ses_busy0', 'prj_1', 'n', '/w', '2.2.5', 0, 0)")
    writer.commit()                                         # rows in the -wal: the database must be copied
    real, n = shutil.copyfile, [0]

    def copyfile(src, dst):
        out = real(src, dst)
        if src == db:                                       # a new row after every copy of the database
            n[0] += 1
            writer.execute("INSERT INTO session_v2 (id, project_id, slug, directory, version, time_created, "
                           "time_updated) VALUES (?, 'prj_1', 'n', '/w', '2.2.5', 0, 0)", (f"ses_busy{n[0]}",))
            writer.commit()
        return out
    monkeypatch.setattr(opencode.shutil, "copyfile", copyfile)
    monkeypatch.setattr(opencode, "COPY_PAUSE", 0)
    try:
        with opencode.Snapshot() as snap:
            assert snap.open(db) is None and db in snap.unsettled
            assert n[0] == opencode.COPY_TRIES and snap.recopies == opencode.COPY_TRIES - 1 and snap.copies == 0
        r = report(os.path.join(data, "opencode-v2.db"))
        assert r["quality"]["opencode_dbs_unsettled"] == 1 and r["quality"].get("calls", 0) == 0
        item = {i["key"]: i for i in data_quality(r)["items"]}["opencode_unsettled"]
        assert not item["ok"] and "again" in item["tip"]
        with pytest.raises(SystemExit) as e:                # nothing could be read: a failed check
            cli.main(["doctor", "--opencode", db])
        assert e.value.code == 1 and "kept changing while it was copied" in capsys.readouterr().out
    finally:
        writer.close()


def test_a_rollback_journal_database_is_read_only_or_copied_when_locked(data):
    """Not WAL: mode=ro takes a shared lock and writes nothing; under an exclusive lock (a write in
    progress) the read-only open fails and the copy is read instead."""
    db = os.path.join(data, "opencode-v2.db")
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode = delete")
    con.close()
    before = folder_state(data)
    assert opencode.in_place_mode(db) == opencode.READ_ONLY
    assert report(data)["quality"]["calls"] == 14 and folder_state(data) == before
    locker = sqlite3.connect(db, isolation_level=None)
    locker.execute("BEGIN EXCLUSIVE")
    try:
        assert opencode.in_place_mode(db) is None
        assert report(data)["quality"]["calls"] == 14
    finally:
        locker.execute("ROLLBACK")
        locker.close()


def test_no_query_touches_any_table_but_the_session_ones(data, monkeypatch):
    seen = []
    real = opencode.connect

    def traced(path, mode):
        con = real(path, mode)
        con.set_trace_callback(seen.append)
        return con
    monkeypatch.setattr(opencode, "connect", traced)
    report(data)
    sql = "\n".join(seen).lower()
    assert "session_message" in sql and "account" not in sql and "credential" not in sql


# --- privacy (condition 2) ------------------------------------------------------------------------

def test_tool_text_never_reaches_python_except_a_shell_command_and_an_error(built):
    """Every tool input and result in the fixture holds CANARY. Only a shell command (its program is the
    label) and a failed tool's error (transient errors are never waste) are read; prompts are read to tell
    who started a turn. Every other input and every result is a length and an opaque id."""
    for sid in (fx.MAIN, fx.CHILD, fx.FORK, fx.OLD, fx.OLDCHILD):
        ents, _ = session_entries(built, sid)
        for e in ents:
            c = e["message"]["content"]
            if e["type"] == "user" and isinstance(c, str):
                continue                                                    # a prompt
            for b in (c if isinstance(c, list) else []):
                if b["type"] == "tool_use" and b["name"] == "Bash":
                    continue
                if b["type"] == "tool_result" and b["_result"][1]:
                    assert fx.CANARY in b["_result"][3]                     # the error message, cut to 1000
                    continue
                assert fx.CANARY not in json.dumps(b, default=str), (sid, b)


def test_no_prompt_input_result_or_token_in_the_report_json_or_html(built, tmp_path, capsys):
    r = report(built)
    page = report_html.render_html(r)
    assert fx.CANARY not in json.dumps(r) and fx.CANARY not in page
    assert "OpenCode sessions (experimental)" in page and "list API prices" in page
    cli.main(["doctor", "--opencode", built])
    assert fx.CANARY not in capsys.readouterr().out


# --- Isomux office --------------------------------------------------------------------------------

@pytest.fixture
def office(built, tmp_path, monkeypatch):
    """An Isomux office with one OpenCode profile; agent-100-aaaa runs ses_main (its log is named by it)."""
    from conftest import FAKE_API, fake_urlopen
    home = tmp_path / "home"
    shutil.copytree(built, home / ".isomux" / "opencode" / "profiles" / "p1" / "data" / "opencode")
    logs = home / ".isomux" / "logs" / "agent-100-aaaa"
    logs.mkdir(parents=True)
    (logs / f"{fx.MAIN}.jsonl").write_text("{}\n")
    monkeypatch.setattr(sources.urllib.request, "urlopen", fake_urlopen(FAKE_API))
    monkeypatch.setenv("ISOMUX_AGENT_TOKEN", "test-token")
    return str(home)


def test_isomux_office_maps_opencode_sessions_to_agents(office):
    pricing.set_prices(pricing.load_prices(None))
    r = attribute.build_report(home=office, since=SINCE, until=UNTIL, now=NOW, scope="all", jobs=1)
    r = json.loads(json.dumps(r, default=list))
    g = r["groups"]
    assert g["agent:Worker A | Dev"]["calls"] == 10         # ses_main's 9 and its sub-agent's 1
    assert g["agent:" + attribute.UNMAPPED + " | ?"]["calls"] == 4  # the fork and the 1.x sessions: no agent log
    assert r["quality"]["sessions_unmapped"] == 3
    assert r["pairs"]["Worker B -> Worker A"]["tokens"] == 60 + 90 + 12960 + 120  # the turn agent-200-bbbb started
    assert fx.CANARY not in json.dumps(r)


def test_isomux_scope_mine_skips_other_sessions(office):
    r = attribute.build_report(home=office, since=SINCE, until=UNTIL, now=NOW, scope="mine", jobs=1)
    assert r["groups"]["office"]["calls"] == 10 and r["quality"]["sessions_out_of_scope"] == 3


# --- CLI ------------------------------------------------------------------------------------------

def test_default_source_falls_back_to_opencode(tmp_path, built):
    shutil.copytree(built, tmp_path / ".local" / "share" / "opencode")
    assert cli.default_source(str(tmp_path)) == "opencode"
    (tmp_path / ".codex" / "sessions").mkdir(parents=True)
    assert cli.default_source(str(tmp_path)) == "codex"


def test_cli_report_doctor_and_watch(built, tmp_path, capsys, monkeypatch):
    out = tmp_path / "r.json"
    cli.main(["report", "--no-config", "--opencode", built, "--since", "2026-12-13", "--until", "2026-12-14",
              "--json", str(out), "--jobs", "1"])
    r = json.loads(out.read_text())
    assert r["source"] == "opencode" and r["groups"]["office"]["calls"] == 14
    cli.main(["report", "--no-config", "--opencode", os.path.join(built, "opencode.db"), "--since", "2026-12-13",
              "--until", "2026-12-14", "--json", str(out), "--jobs", "1"])
    assert json.loads(out.read_text())["groups"]["office"]["calls"] == 2 + 1 + 1   # the 1.x file alone
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--no-config", "--opencode", str(tmp_path / "none")])
    assert e.value.code == 2 and "no OpenCode database" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["report", "--no-config", "--opencode", built, "--codex"])
    assert "use only one of" in capsys.readouterr().err
    cli.main(["doctor", "--opencode", built])
    text = capsys.readouterr().out
    assert "OpenCode sessions (experimental)" in text and "3 sessions and 2 sub-agent sessions (2 from OpenCode 1.x)" in text
    assert "Read in place, read-only." in text and "14 model calls" in text
    cli.main(["doctor", built])                              # found by looking at the folder
    assert "OpenCode sessions (experimental)" in capsys.readouterr().out
    monkeypatch.setattr(cli, "default_source", lambda home=None: "opencode")
    with pytest.raises(SystemExit) as e:
        cli.main(["watch", "--once", "--no-config"])
    assert e.value.code == 2 and "report --opencode" in capsys.readouterr().err


def test_a_session_whose_time_updated_lags_still_counts(data):
    """The window keeps a session by its latest row, not only by session_v2.time_updated."""
    con = sqlite3.connect(os.path.join(data, "opencode-v2.db"))
    con.execute("UPDATE session_v2 SET time_updated = ? WHERE id = ?", (fx.t(-600), fx.CHILD))
    con.commit()
    con.close()
    assert report(data)["groups"]["agent:general | cart"]["calls"] == 1
