# SPDX-License-Identifier: Apache-2.0
"""Builds synthetic OpenCode databases for the tests (#118). Run: python3 -I tests/fixtures/opencode/make_opencode_fixtures.py DIR

Built from OpenCode's source (sst/opencode, packages/core/src/session and packages/schema), not from
real logs. The tests build them in a temporary folder: a SQLite file is not byte-for-byte the same
across SQLite versions, so none is committed. All on 2026-12-13 (UTC).

opencode-v2.db (2.x tables, the DDL OpenCode writes):
  ses_main    a member's turn: shell (pytest), read, the same read again (identical: waste), edit (its
              content in session_part, as OpenCode keeps it), a failed shell call, a text answer: 6 calls;
              then a turn started by another agent (Isomux header) that spawns a sub-agent: 1 call;
              then a turn OpenCode starts itself (a system notice after idle) and a compaction: 2 calls.
  ses_child   the sub-agent (agent "general"): 1 call
  ses_fork    a fork of ses_main: it copies main's first rows (2 assistant rows): 1 call of its own
  account     OpenCode's account table, with a token: never opened
opencode.db (1.x tables): an older install
  ses_old       one assistant message with two steps (step-finish parts): 2 calls
  ses_oldchild  its sub-agent (agent "explore"): 1 call
  ses_main      also here (a 1.x row OpenCode migrated into 2.x): read from 2.x only
Every prompt, tool input, tool result, error and the account token holds CANARY, which must never reach a report.
"""
import json, os, sqlite3, sys
from datetime import datetime, timezone

CANARY = "CANARY-opencode-118"
SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"
T0 = int(datetime(2026, 12, 13, 9, tzinfo=timezone.utc).timestamp() * 1000)
MAIN, CHILD, FORK, OLD, OLDCHILD = "ses_main", "ses_child", "ses_fork", "ses_old", "ses_oldchild"


def t(minute, second=0):
    return T0 + (minute * 60 + second) * 1000


# The 2.x tables as OpenCode creates them (packages/core/src/database/schema.gen.ts), session tables only.
V2_DDL = """
CREATE TABLE `session_v2` (`id` text PRIMARY KEY, `project_id` text NOT NULL, `workspace_id` text, `parent_id` text,
  `fork_session_id` text, `fork_boundary` text, `slug` text NOT NULL, `directory` text NOT NULL, `path` text,
  `title` text, `version` text NOT NULL, `share_url` text, `summary_additions` integer, `summary_deletions` integer,
  `summary_files` integer, `summary_diffs` text, `metadata` text, `cost` real DEFAULT 0 NOT NULL,
  `tokens_input` integer DEFAULT 0 NOT NULL, `tokens_output` integer DEFAULT 0 NOT NULL,
  `tokens_reasoning` integer DEFAULT 0 NOT NULL, `tokens_cache_read` integer DEFAULT 0 NOT NULL,
  `tokens_cache_write` integer DEFAULT 0 NOT NULL, `revert` text, `permission` text, `agent` text, `model` text,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL, `time_busy` integer, `time_idle` integer,
  `time_viewed` integer, `idle_outcome` text, `time_compacting` integer, `time_archived` integer,
  `time_suspended` integer, `resume_attempts` integer DEFAULT 0 NOT NULL);
CREATE TABLE `session_message` (`id` text PRIMARY KEY, `session_id` text NOT NULL, `type` text NOT NULL,
  `seq` integer NOT NULL, `time_created` integer NOT NULL, `time_updated` integer NOT NULL, `data` text NOT NULL);
CREATE TABLE `session_part` (`message_id` text NOT NULL, `session_id` text NOT NULL, `ordinal` integer NOT NULL,
  `type` text NOT NULL, `call_id` text, `time_created` integer NOT NULL, `time_updated` integer NOT NULL,
  `data` text NOT NULL, CONSTRAINT `session_part_pk` PRIMARY KEY(`message_id`, `ordinal`));
CREATE TABLE `account` (`id` text PRIMARY KEY, `email` text NOT NULL, `url` text NOT NULL,
  `access_token` text NOT NULL, `refresh_token` text NOT NULL, `token_expiry` integer,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL);
"""

# The 1.x tables (the columns OpenCode's 1.x -> 2.x migration reads).
V1_DDL = """
CREATE TABLE `session` (`id` text PRIMARY KEY, `project_id` text NOT NULL, `parent_id` text, `slug` text NOT NULL,
  `directory` text NOT NULL, `title` text NOT NULL, `version` text NOT NULL, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL);
CREATE TABLE `message` (`id` text PRIMARY KEY, `session_id` text NOT NULL, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL, `data` text NOT NULL);
CREATE TABLE `part` (`id` text PRIMARY KEY, `message_id` text NOT NULL, `session_id` text NOT NULL,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL, `data` text NOT NULL);
"""


def tokens(inp, out, read=0, write=0, reasoning=0):
    return {"input": inp, "output": out, "reasoning": reasoning, "cache": {"read": read, "write": write}}


def text_content(text):
    return [{"type": "text", "text": text}]


def tool(cid, name, inp, result, created, status="completed"):
    state = {"status": status, "input": inp}
    if status == "completed":
        state["content"] = text_content(result)
    else:
        state["error"] = {"type": "tool", "message": result}
    return {"type": "tool", "id": cid, "name": name, "state": state, "time": {"created": created, "completed": created + 900}}


def assistant(agent, model, ms, tok, content, finish="tool-calls", cost=0.01):
    return {"agent": agent, "model": {"id": model, "providerID": "anthropic", "variant": "default"},
            "finish": finish, "time": {"created": ms, "completed": ms + 1500}, "tokens": tok, "cost": cost,
            "content": content}


def main_rows():
    """ses_main's rows: (type, time, data); the edit call's content goes to session_part (see parts())."""
    read = {"path": "/work/cart/cart.py"}
    return [
        ("user", t(0), {"text": f"[Sam] Fix the failing cart tests. {CANARY}", "time": {"created": t(0)}}),
        ("assistant", t(0, 1), assistant("build", SONNET, t(0, 1), tokens(12000, 150, 0, 12000), [
            tool("call_1", "shell", {"command": f"pytest tests/test_cart.py -q -k {CANARY}"},
                 f"1 failed, 11 passed {CANARY}", t(0, 3))])),
        ("assistant", t(0, 10), assistant("build", SONNET, t(0, 10), tokens(40, 60, 12000, 300), [
            tool("call_2", "read", read, f"def total(): ...  {CANARY}", t(0, 11))])),
        ("assistant", t(0, 20), assistant("build", SONNET, t(0, 20), tokens(30, 60, 12300, 100), [
            tool("call_3", "read", read, f"def total(): ...  {CANARY}", t(0, 21))])),
        ("assistant", t(0, 30), assistant("build", SONNET, t(0, 30), tokens(40, 380, 12400, 420), [])),
        ("assistant", t(0, 40), assistant("build", SONNET, t(0, 40), tokens(30, 50, 12820, 80), [
            tool("call_5", "shell", {"command": f"pytest -q {CANARY}"}, f"collection error {CANARY}", t(0, 41),
                 status="error")])),
        ("assistant", t(0, 50), assistant("build", SONNET, t(0, 50), tokens(30, 40, 12900, 60),
                                          text_content(f"Fixed; 12 passed. {CANARY}"), finish="stop")),
        ("idle", t(0, 51), {"outcome": "succeeded", "time": {"created": t(0, 51)}}),
        ("user", t(5), {"text": f"\"Reviewer\" (agent id: agent-200-bbbb, same manager) from Room \"Dev\" "
                                f"Please split the patch per module. {CANARY}", "time": {"created": t(5)}}),
        ("assistant", t(5, 2), assistant("build", SONNET, t(5, 2), tokens(60, 90, 12960, 120), [
            tool("call_6", "subagent", {"agent": "general", "prompt": f"Split the patch. {CANARY}"},
                 f"Done: 2 commits. {CANARY}", t(5, 3))])),
        ("idle", t(5, 30), {"outcome": "succeeded", "time": {"created": t(5, 30)}}),
        ("system", t(10), {"text": f"A background job finished. {CANARY}", "time": {"created": t(10)}}),
        ("assistant", t(10, 1), assistant("build", SONNET, t(10, 1), tokens(50, 30, 13140, 40),
                                          text_content("Noted."), finish="stop")),
        ("compaction", t(10, 5), {"status": "completed", "reason": "auto", "summary": f"summary {CANARY}",
                                  "model": {"id": SONNET, "providerID": "anthropic"},
                                  "tokens": tokens(13200, 400), "cost": 0.05, "time": {"created": t(10, 5)}}),
        ("idle", t(10, 9), {"outcome": "succeeded", "time": {"created": t(10, 9)}}),
    ]


def parts():
    """session_part rows: (message index in main_rows, ordinal, type, call id, data without its type)."""
    edit = tool("call_4", "edit", {"path": "/work/cart/cart.py", "oldString": f"a {CANARY}", "newString": "b"},
                f"ok {CANARY}", t(0, 31))
    edit.pop("type")
    return [(4, 0, "tool", "call_4", edit), (4, 1, "text", None, {"text": f"Editing. {CANARY}"})]


def child_rows():
    return [
        ("user", t(5, 3), {"text": f"Split the patch per module. {CANARY}", "time": {"created": t(5, 3)}}),
        ("assistant", t(5, 4), assistant("general", HAIKU, t(5, 4), tokens(9000, 70), [
            tool("call_a", "shell", {"command": f"git diff --stat {CANARY}"}, f" cart.py | 4 ++-- {CANARY}",
                 t(5, 5))])),
    ]


def fork_rows():
    """A fork made at 09:20: it copies main's first three rows (their own times kept), then its own turn."""
    copied = main_rows()[:3]
    return copied + [
        ("user", t(20, 1), {"text": f"[Sam] Try another fix. {CANARY}", "time": {"created": t(20, 1)}}),
        ("assistant", t(20, 2), assistant("build", SONNET, t(20, 2), tokens(80, 120, 12000, 200), [
            tool("call_f1", "shell", {"command": f"pytest -k totals {CANARY}"}, f"ok {CANARY}", t(20, 3))])),
    ]


def build_v2(path):
    con = sqlite3.connect(path)
    con.executescript(V2_DDL)
    con.execute("PRAGMA journal_mode = wal")
    con.execute("INSERT INTO account VALUES ('acc_1', ?, 'https://example.invalid', ?, ?, NULL, ?, ?)",
                (f"{CANARY}@example.invalid", f"token-{CANARY}", f"refresh-{CANARY}", T0, T0))
    sessions = [(MAIN, None, None, "build", t(0), t(10, 9), main_rows()),
                (CHILD, MAIN, None, "general", t(5, 3), t(5, 6), child_rows()),
                (FORK, None, MAIN, "build", t(20), t(20, 5), fork_rows())]
    for sid, parent, fork, agent, created, updated, rows in sessions:
        con.execute("INSERT INTO session_v2 (id, project_id, parent_id, fork_session_id, slug, directory, version, "
                    "agent, title, time_created, time_updated) VALUES (?, 'prj_1', ?, ?, ?, '/work/cart', '2.2.5', ?, ?, ?, ?)",
                    (sid, parent, fork, sid, agent, f"title {CANARY}", created, updated))
        for seq, (kind, ms, data) in enumerate(rows):
            con.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (f"msg_{sid}_{seq:02d}", sid, kind, seq, ms, ms, json.dumps(data)))
    for idx, ordinal, kind, cid, data in parts():
        con.execute("INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"msg_{MAIN}_{idx:02d}", MAIN, ordinal, kind, cid, t(0, 31), t(0, 31), json.dumps(data)))
    con.commit()
    con.close()


def v1_assistant(agent, model, ms):
    return {"role": "assistant", "agent": agent, "mode": agent, "modelID": model, "providerID": "anthropic",
            "path": {"cwd": "/work/shop", "root": "/work/shop"}, "time": {"created": ms, "completed": ms + 9000},
            "cost": 0.02, "tokens": tokens(0, 0)}


def build_v1(path):
    con = sqlite3.connect(path)
    con.executescript(V1_DDL)
    for sid, parent, created in ((OLD, None, t(30)), (OLDCHILD, OLD, t(31)), (MAIN, None, t(0))):
        con.execute("INSERT INTO session VALUES (?, 'prj_1', ?, ?, '/work/shop', ?, '1.4.0', ?, ?)",
                    (sid, parent, sid, f"title {CANARY}", created, created + 60000))
    msgs = [  # (id, session, time, data, [parts])
        ("msg_o1", OLD, t(30), {"role": "user", "time": {"created": t(30)}}, [
            {"type": "text", "text": f"[Sam] Add the discount rule. {CANARY}"},
            {"type": "text", "text": f"ignored context {CANARY}", "ignored": True}]),
        ("msg_o2", OLD, t(30, 1), v1_assistant("build", SONNET, t(30, 1)), [
            {"type": "step-start"},
            {"type": "tool", "callID": "toolu_1", "tool": "bash",
             "state": {"status": "completed", "input": {"command": f"grep -rn discount {CANARY}"},
                       "output": f"shop.py:3 {CANARY}", "title": "grep", "metadata": {},
                       "time": {"start": t(30, 3), "end": t(30, 4)}}},
            {"type": "step-finish", "reason": "tool-calls", "cost": 0.01, "tokens": tokens(8000, 90, 0, 8000)},
            {"type": "step-start"},
            {"type": "text", "text": f"Added. {CANARY}"},
            {"type": "step-finish", "reason": "stop", "cost": 0.01, "tokens": tokens(40, 30, 8000, 120)}]),
        ("msg_c1", OLDCHILD, t(31), {"role": "user", "time": {"created": t(31)}}, [
            {"type": "text", "text": f"Find the tests. {CANARY}"}]),
        ("msg_c2", OLDCHILD, t(31, 1), v1_assistant("explore", HAIKU, t(31, 1)), [
            {"type": "step-start"},
            {"type": "tool", "callID": "toolu_2", "tool": "glob",
             "state": {"status": "completed", "input": {"pattern": f"tests/** {CANARY}"}, "output": f"x {CANARY}",
                       "title": "glob", "metadata": {}, "time": {"start": t(31, 2), "end": t(31, 3)}}},
            {"type": "step-finish", "reason": "tool-calls", "cost": 0.001, "tokens": tokens(5000, 40)}]),
        ("msg_m1", MAIN, t(0), {"role": "user", "time": {"created": t(0)}}, [
            {"type": "text", "text": f"[Sam] the 1.x copy of ses_main {CANARY}"}]),
        ("msg_m2", MAIN, t(0, 1), v1_assistant("build", SONNET, t(0, 1)), [
            {"type": "step-start"},
            {"type": "step-finish", "reason": "stop", "cost": 0.5, "tokens": tokens(99999, 999)}]),
    ]
    n = 0
    for mid, sid, ms, data, prts in msgs:
        data = dict(data, id=mid, sessionID=sid)
        con.execute("INSERT INTO message VALUES (?, ?, ?, ?, ?)", (mid, sid, ms, ms, json.dumps(data)))
        for p in prts:
            n += 1
            p = dict(p, id=f"prt_{n:03d}", messageID=mid, sessionID=sid)
            con.execute("INSERT INTO part VALUES (?, ?, ?, ?, ?, ?)", (p["id"], mid, sid, ms + n * 100, ms + n * 100,
                                                                   json.dumps(p)))
    con.commit()
    con.close()


def build(root):
    """Write opencode-v2.db and opencode.db under root (an OpenCode data folder)."""
    os.makedirs(root, exist_ok=True)
    build_v2(os.path.join(root, "opencode-v2.db"))
    build_v1(os.path.join(root, "opencode.db"))
    return root


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: make_opencode_fixtures.py DIR")
    print(build(sys.argv[1]))
