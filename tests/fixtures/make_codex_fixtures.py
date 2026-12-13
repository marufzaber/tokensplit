# SPDX-License-Identifier: Apache-2.0
"""Writes the synthetic Codex CLI home in tests/fixtures/codex (#114). Run: python3 -I tests/fixtures/make_codex_fixtures.py

Built from Codex's rollout format (openai/codex, codex-rs/history and codex-rs/protocol), not from
real logs. Five threads, all on 2026-12-13 (UTC):
  main       a member's turn (shell, patch, a web search, a text answer) and a turn started by another
             agent that spawns a sub-agent: 4 calls
  sub        the spawned sub-agent ("split", agent path /root/split); its file starts with the parent's inherited context, a
             tool call and a token_count included (trap 2): 1 call of its own
  fork       a user fork of main; it copies main's first turn, usage records included (trap 1): 1 call
             of its own
  legacy     an older Codex: no usage records, token_count per response, one repeated: 2 calls
  legacy-fork  an older fork: its copied token_count lines cannot be told apart: not counted
Every prompt, command, patch, tool output and message holds CANARY, which must never reach a report.
"""
import json, os, sys

CANARY = "CANARY-codex-114"
MODEL = "gpt-6.2-sol"
MAIN, SUB, FORK, LEGACY, LEGACY_FORK = (f"019b1c2e-0000-7000-8000-00000000000{i}" for i in range(1, 6))
DAY = "2026/12/13"
HERE = os.path.dirname(os.path.abspath(__file__))


def ts(minute, second=0.0):
    return f"2026-12-13T09:{minute:02d}:{second:06.3f}Z"


def line(t, kind, payload, ordinal=None):
    e = {"timestamp": t, "type": kind, "payload": payload}
    if ordinal is not None:
        e = {"timestamp": t, "ordinal": ordinal, "type": kind, "payload": payload}
    return e


def usage(inp, cached, out, reasoning=0):
    return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
            "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}


def record(thread, turn, rid, u):
    return {"thread_id": thread, "turn_id": turn, "session_id": MAIN if thread == SUB else thread, "root_turn_id": turn, "response_id": rid,
            "model": MODEL, "usage": u, "turn_token_usage": u, "thread_token_usage": u}


def meta(thread, **kw):
    m = {"id": thread, "session_id": thread, "timestamp": ts(0), "cwd": "/work/cart", "originator": "codex_cli_rs",
         "cli_version": "0.140.0", "source": "cli", "model_provider": "openai", "history_mode": "legacy"}
    m.update(kw)
    return m


def user(text):
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


def started(turn, trigger="user", agent=None):
    return {"type": "turn_started", "turn_id": turn,
            "turn_attribution": {"turn_id": turn, "turn_trigger": trigger, "parent_turn_id": None,
                                 "initiating_agent_path": agent, "root_turn_id": turn}}


def call(name, args, cid):
    return {"type": "function_call", "name": name, "arguments": json.dumps(args), "call_id": cid}


def output(cid, text, kind="function_call_output"):
    return {"type": kind, "call_id": cid, "output": text}


def main_turn_one():
    """main's first turn (also copied by the fork)."""
    return [
        line(ts(0, 0.2), "turn_context", {"turn_id": "t1", "cwd": "/work/cart", "approval_policy": "on-request",
                                          "model": MODEL, "effort": "medium"}),
        line(ts(0, 0.21), "event_msg", started("t1")),
        line(ts(0, 0.22), "response_item", user(f"[Sam] Fix the failing cart tests. {CANARY}")),
        line(ts(0, 4.0), "response_item", {"type": "reasoning", "summary": [], "encrypted_content": "opaque"}),
        line(ts(0, 4.1), "response_item", call("exec_command", {"cmd": f"pytest tests/test_cart.py -q -k {CANARY}"},
                                               "call_1")),
        line(ts(0, 4.3), "token_usage_record", record(MAIN, "t1", "resp_1", usage(12000, 0, 180, 120))),
        line(ts(0, 9.0), "response_item", output("call_1", f"1 failed, 11 passed {CANARY}")),
        line(ts(0, 12.0), "response_item", {"type": "custom_tool_call", "name": "apply_patch", "call_id": "call_2",
                                            "input": f"*** Begin Patch\n*** Update File: cart.py\n+# {CANARY}\n"}),
        # the output is written before its call's usage record: it waits for the call
        line(ts(0, 12.1), "response_item", output("call_2", f"Success. {CANARY}", "custom_tool_call_output")),
        line(ts(0, 12.2), "token_usage_record", record(MAIN, "t1", "resp_2", usage(12600, 11900, 420, 200))),
        line(ts(0, 15.0), "response_item", {"type": "web_search_call", "id": "ws_1", "status": "completed",
                                            "action": {"type": "search", "query": CANARY}}),
        line(ts(0, 15.05), "response_item", {"type": "message", "role": "assistant", "phase": "final_answer",
                                             "content": [{"type": "output_text", "text": f"Fixed. {CANARY}"}]}),
        line(ts(0, 15.1), "token_usage_record", record(MAIN, "t1", "resp_3", usage(13100, 12500, 60))),
        line(ts(0, 15.2), "event_msg", {"type": "turn_complete", "turn_id": "t1"}),
    ]


def main_thread():
    return [line(ts(0, 0.1), "session_meta", meta(MAIN)),
            line(ts(0, 0.15), "response_item", {"type": "message", "role": "developer",
                                                "content": [{"type": "input_text", "text": f"rules {CANARY}"}]}),
            line(ts(0, 0.16), "response_item", user(f"<environment_context>cwd {CANARY}</environment_context>")),
            *main_turn_one(),
            line(ts(5), "inter_agent_communication", {"author": "/root/reviewer", "recipient": "/root",
                                                      "other_recipients": [], "content": f"Split the patch. {CANARY}",
                                                      "trigger_turn": True}),
            line(ts(5, 0.1), "event_msg", started("t2", "queue", "/root/reviewer")),
            line(ts(5, 3.0), "response_item", call("spawn_agent", {"task_name": "split", "message": CANARY}, "call_3")),
            line(ts(5, 3.2), "token_usage_record", record(MAIN, "t2", "resp_4", usage(13600, 13000, 90, 30))),
            line(ts(5, 3.3), "response_item", output("call_3", f"spawned {CANARY}")),
            line(ts(5, 9.0), "event_msg", {"type": "turn_complete", "turn_id": "t2"})]


def sub_thread():
    spawn = {"parent_thread_id": MAIN, "depth": 1, "agent_path": "/root/split", "agent_nickname": "Ada",
             "agent_role": "worker"}
    return [line(ts(5, 3.3), "session_meta", meta(SUB, session_id=MAIN, parent_thread_id=MAIN, source={"subagent": {"thread_spawn": spawn}},
                                              agent_path="/root/split", agent_nickname="Ada", agent_role="worker",
                                              subagent_history_start_ordinal=4, history_mode="paginated"), 0),
            # inherited from the parent: must not count (trap 2)
            line(ts(5, 3.31), "response_item", user(f"[Sam] Fix the failing cart tests. {CANARY}"), 1),
            line(ts(5, 3.32), "response_item", call("exec_command", {"cmd": f"pytest {CANARY}"}, "call_inh"), 2),
            line(ts(5, 3.33), "event_msg", {"type": "token_count", "info": {
                "total_token_usage": usage(12000, 0, 180), "last_token_usage": usage(12000, 0, 180)}}, 3),
            # its own work
            line(ts(5, 3.4), "event_msg", started("c1", "user", "/root"), 4),
            line(ts(5, 3.41), "response_item", user(f"Split the patch per module. {CANARY}"), 5),
            line(ts(5, 6.0), "response_item", call("exec_command", {"cmd": f"git diff --stat {CANARY}"}, "call_a"), 6),
            line(ts(5, 6.2), "token_usage_record", record(SUB, "c1", "resp_a", usage(9000, 8200, 70, 20)), 7),
            line(ts(5, 6.3), "response_item", output("call_a", f"cart.py | 2 + {CANARY}"), 8)]


def fork_thread():
    return [line(ts(10), "session_meta", meta(FORK, forked_from_id=MAIN, timestamp=ts(10))),
            *main_turn_one(),  # copied from main, its usage records included (trap 1)
            line(ts(10, 0.1), "event_msg", started("f1")),
            line(ts(10, 0.2), "response_item", user(f"[Sam] Now add a test for totals. {CANARY}")),
            line(ts(10, 3.0), "response_item", call("exec_command", {"cmd": f"pytest -k totals {CANARY}"}, "call_f1")),
            line(ts(10, 3.2), "token_usage_record", record(FORK, "f1", "resp_f1", usage(14000, 13000, 100))),
            line(ts(10, 4.0), "response_item", output("call_f1", f"1 passed {CANARY}"))]


def legacy_thread():
    u1, u2 = usage(8000, 0, 100), usage(8500, 7900, 50)
    t1 = u1
    t2 = {k: u1[k] + u2[k] for k in u1}
    return [line(ts(20), "session_meta", meta(LEGACY, timestamp=ts(20), cli_version="0.40.0")),
            line(ts(20, 0.1), "turn_context", {"cwd": "/work/cart", "approval_policy": "on-request", "model": MODEL}),
            line(ts(20, 0.2), "response_item", user(f"[Sam] Review the cart module. {CANARY}")),
            line(ts(20, 3.0), "response_item", call("shell", {"command": ["bash", "-lc", f"grep -n total cart.py # {CANARY}"]},
                                                    "call_l1")),
            line(ts(20, 3.1), "event_msg", {"type": "token_count", "info": {"total_token_usage": t1,
                                                                            "last_token_usage": u1}}),
            line(ts(20, 4.0), "response_item", output("call_l1", f"12: total = 0 {CANARY}")),
            line(ts(20, 6.0), "response_item", {"type": "message", "role": "assistant",
                                                "content": [{"type": "output_text", "text": f"Looks fine. {CANARY}"}]}),
            line(ts(20, 6.1), "event_msg", {"type": "token_count", "info": {"total_token_usage": t2,
                                                                            "last_token_usage": u2}}),
            # the same totals again (a rate-limit update): not a new call
            line(ts(20, 6.2), "event_msg", {"type": "token_count", "info": {"total_token_usage": t2,
                                                                            "last_token_usage": u2}}),
            line(ts(20, 6.3), "event_msg", {"type": "token_count", "info": None, "rate_limits": {}})]


def legacy_fork_thread():
    u = usage(8000, 0, 100)
    return [line(ts(30), "session_meta", meta(LEGACY_FORK, forked_from_id=LEGACY, timestamp=ts(30),
                                              cli_version="0.40.0")),
            line(ts(30, 0.1), "turn_context", {"cwd": "/work/cart", "approval_policy": "on-request", "model": MODEL}),
            line(ts(30, 0.2), "response_item", user(f"[Sam] Review the cart module. {CANARY}")),
            line(ts(30, 0.3), "event_msg", {"type": "token_count", "info": {"total_token_usage": u,
                                                                            "last_token_usage": u}}),
            line(ts(30, 1.0), "response_item", user(f"[Sam] And the tests? {CANARY}")),
            line(ts(30, 2.0), "event_msg", {"type": "token_count", "info": {
                "total_token_usage": {k: 2 * v for k, v in u.items()}, "last_token_usage": u}})]


FILES = {
    f"rollout-2026-12-13T09-00-00-{MAIN}.jsonl": main_thread,
    f"rollout-2026-12-13T09-05-03-{SUB}.jsonl": sub_thread,
    f"rollout-2026-12-13T09-10-00-{FORK}.jsonl": fork_thread,
    f"rollout-2026-12-13T09-20-00-{LEGACY}.jsonl": legacy_thread,
    f"rollout-2026-12-13T09-30-00-{LEGACY_FORK}.jsonl": legacy_fork_thread,
}


def build(root):
    """Write the Codex home (with sessions/YYYY/MM/DD/) under root."""
    day = os.path.join(root, "sessions", *DAY.split("/"))
    os.makedirs(day, exist_ok=True)
    for name, make in FILES.items():
        with open(os.path.join(day, name), "w") as fh:
            for e in make():
                fh.write(json.dumps(e, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "codex"))
