#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Generate the synthetic fixture office used by the tests.

Everything here is made up: no real transcripts, names or tokens. Every free-text
string carries the marker CANARY so tests can prove no conversation text reaches
a report.

Run:  python3 -I tests/fixtures/make_fixtures.py      (rewrites tests/fixtures/office)
tests/test_fixtures_fresh.py fails if the committed files drift from this script.
"""
import json, os, sys
from datetime import datetime, timedelta, timezone

T0 = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)
MODEL = "claude-opus-5-5"
PROJ = os.path.join("provider-homes", "p1", "claude", "projects", "-home-fixture")
AGENT_ID = "agent-100-aaaa"  # sender id used in agent-to-agent prompts


def usage(inp=1000, out=100, cache_read=0, cache_write=0, w5=None, w1=None):
    u = {"input_tokens": inp, "output_tokens": out,
         "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": cache_write}
    if w5 is not None or w1 is not None:
        u["cache_creation"] = {"ephemeral_5m_input_tokens": w5 or 0, "ephemeral_1h_input_tokens": w1 or 0}
    return u


class Session:
    def __init__(self, sid):
        self.sid, self.lines, self.n, self.k = sid, [], 0, 0

    def _ts(self):
        self.n += 1
        return (T0 + timedelta(seconds=self.n)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def user(self, content):
        self.lines.append({"type": "user", "uuid": f"{self.sid}-u{self.n}", "timestamp": self._ts(),
                           "sessionId": self.sid, "message": {"role": "user", "content": content}})

    prompt = user

    def call(self, *blocks, u=None, mid=None, model=MODEL):
        mid = mid or f"msg_{self.sid}_{self.n}"
        self.lines.append({"type": "assistant", "uuid": f"{self.sid}-a{self.n}", "timestamp": self._ts(),
                           "sessionId": self.sid,
                           "message": {"id": mid, "model": model, "role": "assistant",
                                       "content": list(blocks), "usage": u or usage()}})
        return mid

    def tool(self, name, **inp):
        self.k += 1
        return {"type": "tool_use", "id": f"toolu_{self.sid}_{self.k}", "name": name, "input": inp}

    def bash(self, cmd):
        return self.tool("Bash", command=cmd)

    @staticmethod
    def text(t):
        return {"type": "text", "text": t}

    def result(self, block, content, is_error=False):
        r = {"type": "tool_result", "tool_use_id": block["id"], "content": content}
        if is_error:
            r["is_error"] = True
        self.user([r])

    def cost_state(self, total, model_usage):
        self.lines.append({"type": "cost-state", "sessionId": self.sid, "totalCostUSD": total,
                           "modelUsage": model_usage})

    def write(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            for line in self.lines:
                fh.write(json.dumps(line, separators=(",", ":")) + "\n")


def agent_prompt(body):
    return f'"Worker A" (agent id: {AGENT_ID}, same manager) from Room "Dev" {body}'


CURL = 'curl -s localhost:4000{} -H "Authorization: Bearer $ISOMUX_AGENT_TOKEN"'


def sessions():
    S = {}

    # 1. One text-only turn per trigger type.
    s = S["s-triggers"] = Session("s-triggers")
    for p in ["[Sam] CANARY member asks a question",
              agent_prompt("CANARY agent says hi"),
              "[Scheduled message from your own past self] CANARY check the build",
              "--- begin isomux: auto-handoff ---\nCANARY brief\n--- end isomux: auto-handoff ---",
              "[Isomux] CANARY agent was idle",
              "<task-notification>CANARY background job done</task-notification>",
              "Your response above was cut off. CANARY",
              "CANARY plain prompt with no sender marker"]:
        s.prompt(p)
        s.call(s.text("CANARY reply"))

    # 2. Reply-only turn started by an agent (text + a neutral tool, no work).
    s = S["s-reply-only-agent"] = Session("s-reply-only-agent")
    s.prompt(agent_prompt("CANARY can you confirm you got the brief?"))
    b = s.tool("ToolSearch", query="select:SendMessage", max_results=1)
    s.call(b)
    s.result(b, "CANARY schema")
    s.call(s.text("CANARY got it, thanks"))

    # 3. Mixed command: office API + git in one Bash call; and two tools of different kinds in one call.
    s = S["s-mixed-command"] = Session("s-mixed-command")
    s.prompt("[Sam] CANARY finish the task")
    b = s.bash(CURL.format("/api/tasks/7") + " -X PATCH -d '{\"status\":\"done\"}' && git push origin 3-x")
    s.call(b); s.result(b, "CANARY ok")
    b1, b2 = s.tool("SendMessage", to="agent-200-bbbb", message="CANARY done"), s.tool("Edit", file_path="/w/a.py", old_string="a", new_string="b")
    s.call(b1, b2); s.result(b1, "CANARY sent"); s.result(b2, "CANARY edited")
    b = s.bash(CURL.format("/api/tasks") + " | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))'")
    s.call(b); s.result(b, "3")
    b = s.bash(CURL.format("/api/tasks") + " | jq length")
    s.call(b); s.result(b, "3")

    # 4. Member-facing routes are work; messaging an agent is coordination.
    s = S["s-member-routes"] = Session("s-member-routes")
    s.prompt("[Sam] CANARY show me the page")
    for route in ["preview-url", "read-file", "edit-file", "browser", "secret-requests", "diff", "terminal-command", "messages"]:
        b = s.bash(CURL.format(f"/api/agents/agent-300-cccc/{route}") + " -X POST -d @body.json")
        s.call(b); s.result(b, f"CANARY {route} ok")

    # 5. Usage / context checks are monitoring.
    s = S["s-monitoring-routes"] = Session("s-monitoring-routes")
    s.prompt("[Sam] CANARY how much allowance is left?")
    for path in ["/api/agents/agent-300-cccc/subscription", "/api/agents/agent-300-cccc/context", "/api/usage"]:
        b = s.bash(CURL.format(path))
        s.call(b); s.result(b, "CANARY {\"pct\": 40}")

    # 6. Polling stall: identical sleep+check with the same answer; repeated Monitor.
    s = S["s-polling-stall"] = Session("s-polling-stall")
    s.prompt("[Sam] CANARY wait for CI")
    for _ in range(3):
        b = s.bash("sleep 60; gh pr checks 9")
        s.call(b); s.result(b, "CANARY pending")
    for _ in range(2):
        b = s.tool("Monitor", command="until gh pr checks 9 | grep -q pass; do sleep 30; done", timeout_ms=60000)
        s.call(b); s.result(b, "CANARY timed out")
    b = s.bash("sleep 60; gh pr checks 9")
    s.call(b); s.result(b, "CANARY pass")  # new answer: not a stall

    # an incomplete cost record (a run that ended without writing it): cache reads do not match
    s.cost_state(9.99, {MODEL: {"cacheReadInputTokens": 123456, "webSearchRequests": 0}})

    # 7. Waste: identical repeat with identical result; retry after a failure; changed result is not waste.
    s = S["s-waste"] = Session("s-waste")
    s.prompt("[Sam] CANARY fix the test")
    for _ in range(2):
        b = s.tool("Read", file_path="/w/a.py")
        s.call(b); s.result(b, "CANARY print(1)")
    b = s.bash("python3 -m pytest -q"); s.call(b); s.result(b, "CANARY 1 failed", is_error=True)
    b = s.bash("python3 -m pytest -q"); s.call(b); s.result(b, "CANARY 1 failed again", is_error=True)
    b = s.bash("python3 -m pytest -q"); s.call(b); s.result(b, "CANARY 1 passed")
    b = s.tool("Read", file_path="/w/a.py"); s.call(b); s.result(b, "CANARY print(2)")
    # a call with one repeated and one new tool is not waste
    b1, b2 = s.tool("Read", file_path="/w/a.py"), s.tool("Read", file_path="/w/b.py")
    s.call(b1, b2); s.result(b1, "CANARY print(2)"); s.result(b2, "CANARY other")

    # 8. One API call written as several transcript entries with the same message id.
    s = S["s-dup-message-id"] = Session("s-dup-message-id")
    s.prompt("[Sam] CANARY edit it")
    b = s.tool("Edit", file_path="/w/a.py", old_string="x", new_string="y")
    s.call(s.text("CANARY editing"), u=usage(1000, 5), mid="msg_dup_1")
    s.call(b, u=usage(1000, 100), mid="msg_dup_1")
    s.result(b, "CANARY ok")
    s.call(s.text("CANARY done"), u=usage(1200, 50))

    # 9. Carry share and base overhead: exact numbers are computed in tests/test_attribution.py.
    s = S["s-carry-base"] = Session("s-carry-base")
    s.prompt("[Sam] " + "CANARY " + "x" * 387)  # 400 chars -> 100 "tokens" of prompt
    b = s.bash("git status")
    s.call(b, u=usage(200, 100, cache_read=800))  # input_all 1000 -> base 900
    s.result(b, "clean")
    s.prompt(agent_prompt("CANARY " + "y" * 500))
    b = s.tool("Edit", file_path="/w/a.py", old_string="1", new_string="2")
    s.call(b, u=usage(100, 50, cache_read=1500, cache_write=400))  # input_all 2000
    s.result(b, "ok")
    b = s.bash("git diff")
    s.call(b, u=usage(10, 10, cache_read=490))  # input_all 500 < base: base clipped to 500
    s.result(b, "diff")
    # Claude Code's cost record (#3): the three calls ($0.006998 at list prices) plus $0.50 of side
    # costs, of which 10 web searches ($0.10); cache reads match the transcript, so it is complete.
    s.cost_state(0.506998, {MODEL: {"cacheReadInputTokens": 2790, "webSearchRequests": 10}})

    # 10. Skill body and interruption: not new turns / system turn.
    s = S["s-skill"] = Session("s-skill")
    s.prompt("[Sam] CANARY run the skill")
    b = s.tool("Skill", skill="simplify")
    s.call(b); s.result(b, "Launching skill")
    s.user([{"type": "text", "text": "Base directory for this skill: /x\nCANARY skill body"}])
    b = s.bash("git diff"); s.call(b); s.result(b, "CANARY diff")
    s.prompt("[Request interrupted by user]")
    s.call(s.text("CANARY stopped"))

    # 11. Pricing edge cases: dated model id, unknown model, 1h cache writes.
    s = S["s-pricing"] = Session("s-pricing")
    s.prompt("[Sam] CANARY price me")
    s.call(s.text("a"), model="claude-opus-5-5-20261101", u=usage(1000, 100))
    s.call(s.text("b"), model="gpt-unknown", u=usage(1000, 100))
    s.call(s.text("c"), u=usage(0, 0, cache_write=3000, w5=1000, w1=2000))

    # 12. Parent session that spawns a sub-agent, plus the sub-agent's own file.
    s = S["s-parent"] = Session("s-parent")
    s.prompt("[Sam] CANARY research this")
    b = s.tool("Agent", description="research", prompt="CANARY look it up", subagent_type="Explore")
    s.call(b); s.result(b, "CANARY findings")
    sub = S["s-parent/subagents/agent-a1"] = Session("agent-a1")
    sub.prompt("CANARY look it up")
    b = sub.tool("Grep", pattern="CANARY"); sub.call(b); sub.result(b, "CANARY match")
    sub.call(sub.text("CANARY summary"))

    # 13. Isomux housekeeping (chat summary) session and an unmapped session.
    s = S["s-housekeeping"] = Session("s-housekeeping")
    s.prompt("<conversation>CANARY transcript to summarize</conversation>")
    s.call(s.text("CANARY summary"), model="claude-haiku-5-5")
    s = S["s-unmapped"] = Session("s-unmapped")
    s.prompt("CANARY a script calling claude -p")
    s.call(s.text("CANARY answer"))

    # 14. Agent message whose body has a line starting with "[x] " (checklist) - see issue #24.
    s = S["s-agent-checklist"] = Session("s-agent-checklist")
    s.prompt(agent_prompt("CANARY status:\n[x] tests\n[ ] docs"))
    s.call(s.text("CANARY ack"))

    # 15. Fix-and-retest: a failing test run, an edit, then the same command again - see issue #25.
    s = S["s-retry-after-fix"] = Session("s-retry-after-fix")
    s.prompt("[Sam] CANARY make the test pass")
    b = s.bash("python3 -m pytest -q"); s.call(b); s.result(b, "CANARY 1 failed", is_error=True)
    b = s.tool("Edit", file_path="/w/a.py", old_string="1", new_string="2"); s.call(b); s.result(b, "ok")
    b = s.bash("python3 -m pytest -q"); s.call(b); s.result(b, "CANARY 1 passed")

    # 15. Near-duplicate retries after an error (#7): waste only while they keep failing.
    s = S["s-waste-near"] = Session("s-waste-near")
    s.prompt("[Sam] CANARY make the test pass")
    b = s.bash("python3 -m pytest tests/test_a.py"); s.call(b); s.result(b, "CANARY 1 failed", is_error=True)
    b = s.bash("python3 -m pytest tests/test_a.py -x"); s.call(b); s.result(b, "CANARY 1 failed", is_error=True)  # waste
    b = s.bash("python3 -m pytest tests/test_a.py -xq"); s.call(b); s.result(b, "CANARY 1 passed")              # work: it worked
    b = s.tool("Edit", file_path="/w/a.py", old_string="x = 1", new_string="x = 2")
    s.call(b); s.result(b, "CANARY old_string not found", is_error=True)
    b = s.tool("Edit", file_path="/w/a.py", old_string="x = 1 ", new_string="x = 2")
    s.call(b); s.result(b, "CANARY old_string not found", is_error=True)                                         # waste
    b = s.tool("Grep", pattern="CANARY completely different search", path="/w"); s.call(b)
    s.result(b, "CANARY no match", is_error=True)                                                                # work: not similar
    # QA repro on #45: a different test id is new information, even with a near-identical error
    b = s.bash("python3 -m pytest -q tests/test_report.py::test_a"); s.call(b)
    s.result(b, "CANARY FAILED tests/test_report.py::test_a - AssertionError: assert 1 == 2", is_error=True)
    b = s.bash("python3 -m pytest -q tests/test_report.py::test_b"); s.call(b)
    s.result(b, "CANARY FAILED tests/test_report.py::test_b - AssertionError: assert 1 == 2", is_error=True)   # work

    # 16. Re-reading a file with nothing changed (#7), and what counts as a change (#25).
    s = S["s-reread"] = Session("s-reread")
    s.prompt("[Sam] CANARY look at a.py")
    b = s.tool("Read", file_path="/w/a.py"); s.call(b); s.result(b, "CANARY a1")
    b = s.tool("Read", file_path="/w/a.py", offset=10, limit=5); s.call(b); s.result(b, "CANARY a1 part")    # waste
    b = s.bash("cat /w/a.py"); s.call(b); s.result(b, "CANARY a1")                                            # waste
    b = s.bash("git status && git log -1"); s.call(b); s.result(b, "CANARY clean")                            # read-only
    b = s.tool("Read", file_path="/w/a.py"); s.call(b); s.result(b, "CANARY a1")                              # waste
    b = s.bash(CURL.format("/api/tasks") + " -X POST -d x"); s.call(b); s.result(b, "{}")                     # coordination
    b = s.tool("Read", file_path="/w/a.py"); s.call(b); s.result(b, "CANARY a1")                              # waste
    b = s.bash("git pull"); s.call(b); s.result(b, "CANARY updated")                                          # changes state
    b = s.tool("Read", file_path="/w/a.py"); s.call(b); s.result(b, "CANARY a1")                              # work
    b = s.tool("Read", file_path="/w/a.py", offset=1); s.call(b, u=usage(inp=400)); s.result(b, "CANARY a1")  # context reset: work
    b = s.tool("Write", file_path="/w/a.py", content="CANARY a2"); s.call(b, u=usage(inp=400)); s.result(b, "ok")
    b = s.tool("Read", file_path="/w/a.py", offset=1); s.call(b, u=usage(inp=400)); s.result(b, "CANARY a2")  # work

    # 17. The same URL fetched again and the same web search repeated (#7).
    s = S["s-web"] = Session("s-web")
    s.prompt("[Sam] CANARY research it")
    b = s.tool("WebFetch", url="https://example.com/x", prompt="CANARY title"); s.call(b); s.result(b, "CANARY t")
    b = s.tool("WebFetch", url="https://example.com/x", prompt="CANARY date"); s.call(b); s.result(b, "CANARY d")  # waste
    b = s.tool("WebSearch", query="CANARY Foo bar?"); s.call(b); s.result(b, "CANARY r1")
    b = s.tool("WebSearch", query="canary  foo BAR"); s.call(b); s.result(b, "CANARY r2")                         # waste
    b = s.tool("WebSearch", query="CANARY foo baz"); s.call(b); s.result(b, "CANARY r3")                          # work
    b = s.tool("WebSearch", query="CANARY foo bar"); s.call(b, u=usage(inp=400)); s.result(b, "CANARY r4")        # context reset: work

    # 18. Repeats that are not waste (#7): transient errors, new errors, other options, growing files.
    s = S["s-waste-exempt"] = Session("s-waste-exempt")
    s.prompt("[Sam] CANARY keep going")
    b = s.tool("WebSearch", query="CANARY q"); s.call(b); s.result(b, "You've hit your usage limit", is_error=True)
    b = s.tool("WebSearch", query="CANARY q"); s.call(b); s.result(b, "CANARY r")                 # retry after a limit
    b = s.bash("make build"); s.call(b); s.result(b, "CANARY missing dependency foo", is_error=True)
    b = s.bash("make build -j1"); s.call(b); s.result(b, "CANARY compiler crashed in bar.c line 9", is_error=True)  # new error
    b = s.tool("WebSearch", query="CANARY q", allowed_domains=["a.example"]); s.call(b); s.result(b, "CANARY r2")  # other domains
    b = s.tool("Read", file_path="/w/run.log"); s.call(b); s.result(b, "CANARY step 1")
    b = s.tool("Read", file_path="/w/run.log", offset=2); s.call(b); s.result(b, "CANARY step 2")  # a log may grow
    return S


# Which agent owns which session (Isomux log folders).
LOG_FILES = {"agent-100-aaaa": ["s-triggers"]}          # mapped by <sid>.jsonl log file
SESSIONS_JSON = {
    "agent-100-aaaa": ["s-reply-only-agent", "s-mixed-command", "s-member-routes", "s-monitoring-routes"],
    "agent-200-bbbb": ["s-polling-stall", "s-waste", "s-dup-message-id", "s-carry-base", "s-skill", "s-pricing",
                       "s-retry-after-fix", "s-waste-near", "s-reread", "s-web",
                       "s-waste-exempt"],
    "agent-300-cccc": ["s-parent", "s-agent-checklist"],   # not in the office API: name from log line
}
LOG_NAMES = {"agent-100-aaaa": "Worker A", "agent-200-bbbb": "Worker B", "agent-300-cccc": "Worker C"}


def build(root):
    for name, s in sessions().items():
        s.write(os.path.join(root, PROJ, name + ".jsonl"))
    for aid, name in LOG_NAMES.items():
        d = os.path.join(root, "logs", aid)
        os.makedirs(d, exist_ok=True)
        first = json.dumps({"type": "system", "text": f'Agent "{name}" ready'}, separators=(",", ":"))
        for sid in LOG_FILES.get(aid, []) + ["log-only-" + aid]:
            with open(os.path.join(d, sid + ".jsonl"), "w") as fh:
                fh.write(first + "\n")
        with open(os.path.join(d, "sessions.json"), "w") as fh:
            json.dump(SESSIONS_JSON.get(aid, []), fh, indent=1)
            fh.write("\n")


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "office"))
