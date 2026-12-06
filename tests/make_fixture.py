# SPDX-License-Identifier: Apache-2.0
"""Build the synthetic fake HOME used by the tests (no real data).

    python3 -I tests/make_fixture.py tests/fixtures/home

Covers every bucket and the session-mapping paths: member / agent / reminder / system turns,
waste (identical repeat and repeat-of-failure), stall (repeated polling), mixed commands,
member-facing office calls, monitoring calls, a call before the window, an unpriced model,
1h cache writes, a subagent transcript, an Isomux chat-summary session and an unmapped session.
"""
import json, os, sys

root = sys.argv[1]
proj = os.path.join(root, ".isomux/provider-homes/p1/claude/projects/-home-x")
logs = os.path.join(root, ".isomux/logs")
n = [0]


def U(t):
    return {"type": "user", "message": {"role": "user", "content": t}}


def R(tid, c, err=False):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "content": c, "is_error": err}]}}


def A(ts, tools=(), text=None, model="claude-opus-5-5", inp=10, cr=20000, cw=500, out=200, w1=None):
    n[0] += 1
    content = [{"type": "text", "text": text}] if text else []
    content += [{"type": "tool_use", "id": tid, "name": name, "input": i} for tid, name, i in tools]
    u = {"input_tokens": inp, "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw, "output_tokens": out}
    if w1 is not None:
        u["cache_creation"] = {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": w1}
    return {"type": "assistant", "timestamp": ts,
            "message": {"id": f"msg_{n[0]}", "model": model, "usage": u, "content": content}}


def write(path, entries):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        for e in entries:
            fh.write(json.dumps(e, separators=(",", ":")) + "\n")  # compact, like real transcripts


def T(day, minute):
    return f"2026-12-0{day}T10:{minute:02d}:00Z"


write(os.path.join(proj, "s-worker.jsonl"), [
    A("2026-11-01T09:00:00Z", text="old call, before the window"),
    U("[Owner] please fix the build"),
    A(T(1, 0), [("t1", "Bash", {"command": "git status"})]), R("t1", "clean"),
    A(T(1, 1), [("t2", "Bash", {"command": "git status"})]), R("t2", "clean"),            # waste
    A(T(1, 2), [("t3", "Bash", {"command": "sleep 30; gh pr list"})]), R("t3", "none"),
    A(T(1, 3), [("t4", "Bash", {"command": "sleep 30; gh pr list"})]), R("t4", "none"),   # stall
    A(T(1, 4), [("t5", "Read", {"file_path": "/x/a.py"})]), R("t5", "boom", True),
    A(T(1, 5), [("t6", "Read", {"file_path": "/x/a.py"})]), R("t6", "ok"),               # waste after failure
    A(T(1, 6), [("t7", "ToolSearch", {"query": "x"})]), R("t7", "found"),                # neutral -> work
    A(T(1, 7), text="done", w1=300),
    U('"Lead" (agent id: agent-lead) from Room "R" please update the task'),
    A(T(2, 0), [("t8", "Bash", {"command": "curl -s localhost:4000/api/tasks -X PATCH"})]), R("t8", "{}"),
    A(T(2, 1), [("t9", "Bash", {"command": "curl -s localhost:4000/api/tasks; git push"})]), R("t9", "{}"),  # mixed
    A(T(2, 2), [("t10", "SendMessage", {"to": "x"})]), R("t10", "sent"),
    A(T(2, 3), [("t11", "Bash", {"command": "curl localhost:4000/api/agents/a/read-file -d f"})]), R("t11", "ok"),
    A(T(2, 4), text="reply only"),
    U("[Scheduled message from your own past self] check usage"),
    A(T(3, 0), [("t12", "Bash", {"command": "curl localhost:4000/api/usage"})]), R("t12", "{}"),  # monitoring
    A(T(3, 1), text="nothing to do"),
    U("[Isomux] wake up"),
    A(T(3, 2), [("t13", "Skill", {"skill": "x"})]), R("t13", "ok"),                      # neutral in system turn
    U("<task-notification>done</task-notification>"),
    A(T(3, 3), [("t14", "mcp__x__y", {})], model="claude-unknown-9"),                    # unpriced
])
write(os.path.join(proj, "s-worker", "subagents", "agent-sub1.jsonl"), [
    U("Explore the repo"),
    A(T(1, 30), [("u1", "Grep", {"pattern": "x"})], model="claude-haiku-5-5"), R("u1", "hits"),
    A(T(1, 31), [("u2", "Agent", {"prompt": "y"})], model="claude-haiku-5-5"), R("u2", "ok"),
])
write(os.path.join(proj, "s-lead.jsonl"), [
    U('"Worker" (agent id: agent-worker) from Room "R" done'),
    A(T(2, 10), [("l1", "Bash", {"command": "curl localhost:4000/api/agents?back=1"})], model="claude-sonnet-5-5"),
    R("l1", "[]"),
    U("[Owner] ship it"),
    A(T(2, 11), [("l2", "Edit", {"file_path": "/x/b.py"})], model="claude-fable-5-1"), R("l2", "ok"),
])
write(os.path.join(proj, "s-summary.jsonl"), [U("<conversation>summarize</conversation>"), A(T(4, 0), text="summary")])
write(os.path.join(proj, "s-orphan.jsonl"), [
    U("run the nightly script"), A(T(4, 1), [("o1", "Bash", {"command": "make"})]), R("o1", "ok")])
# Isomux logs: worker mapped by its log file name, lead by sessions.json; names from the "ready" line
write(os.path.join(logs, "agent-worker", "s-worker.jsonl"), [{"msg": 'Agent "Worker" ready'}])
write(os.path.join(logs, "agent-lead", "other.jsonl"), [{"msg": 'Agent "Lead" ready'}])
with open(os.path.join(logs, "agent-lead", "sessions.json"), "w") as fh:
    json.dump(["s-lead"], fh)
