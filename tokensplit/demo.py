# SPDX-License-Identifier: Apache-2.0
"""`tokensplit demo`: a report from a synthetic multi-agent week, with no office and no traces.

The run is generated, not bundled: a seeded script writes Claude Code transcripts for made-up agents
(a Planner, three Workers and a Reviewer) into a temporary folder, and the normal pipeline reads them.
Every bucket, the findings, who-causes-whom and the data-quality box therefore come from the same
code as a real report. Nothing is read from ~/.isomux and the office API is never called.
"""
import json, os, random, tempfile
from datetime import datetime, timedelta, timezone

from .attribute import build_report
from .pricing import BUILTIN, cost

LABEL = "Demo: a synthetic week of made-up agents (not your office)"
ROOM = "Demo: checkout service"
AGENTS = {
    "agent-demo-planner": "Planner",
    "agent-demo-worker-1": "Worker 1",
    "agent-demo-worker-2": "Worker 2",
    "agent-demo-worker-3": "Worker 3",
    "agent-demo-reviewer": "Reviewer",
}
MEMBER = "Sam"
BASE_TOKENS = 18_000     # system prompt and tool definitions every call re-reads
TOKENS_PER_CHAR = 0.3
OFFICE = "localhost:4000"


# A planner's brief and a worker's report are a few thousand characters, as in real teams.
BRIEF = ("Context: the cart module mixes pricing and payment calls; payments move to payments.py behind the "
         "same public API. Constraints: no schema changes, keep cart.charge() as a thin wrapper until the "
         "callers move, one commit per step, tests for every moved function. ") * 8
REPORT = ("Details: moved the charge and refund paths, added tests for both, kept the wrapper. Open questions: "
          "the retry policy for declined cards, and whether refunds need their own task. ") * 8


def _msg_curl(to):
    return (f'curl -s -X POST "{OFFICE}/api/agents/{to}/messages" -H "Authorization: Bearer $T" '
            f"-H 'Content-Type: text/plain' --data-binary @-")


class Session:
    """Writes one Claude Code transcript; input tokens grow with the text in the conversation."""

    def __init__(self, model, start, rng):
        self.model, self.t, self.rng = model, start, rng
        self.entries, self.chars, self.prev_input, self.n = [], 0, 0, 0

    def _ts(self, minutes):
        self.t += timedelta(minutes=minutes)
        return self.t.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def prompt(self, text, gap=30):
        self.entries.append({"type": "user", "timestamp": self._ts(gap),
                             "message": {"role": "user", "content": text}})
        self.chars += len(text)

    def call(self, tools=(), text=None, out=None, model=None, gap=2):
        """One model call; tools = [(name, input, result, is_error)]."""
        self.n += 1
        inp = BASE_TOKENS + int(self.chars * TOKENS_PER_CHAR) + self.rng.randint(0, 40)
        read = min(self.prev_input, inp)
        usage = {"input_tokens": 6, "cache_read_input_tokens": read,
                 "cache_creation_input_tokens": max(0, inp - read - 6),
                 "output_tokens": out or self.rng.randint(150, 900)}
        self.prev_input = inp
        content = [{"type": "text", "text": text}] if text else []
        ids = []
        for i, (name, tin, _, _) in enumerate(tools):
            tid = f"toolu_{self.n:04d}_{i}"
            ids.append(tid)
            content.append({"type": "tool_use", "id": tid, "name": name, "input": tin})
            self.chars += len(json.dumps(tin))
        self.chars += len(text or "")
        self.entries.append({"type": "assistant", "timestamp": self._ts(gap),
                             "message": {"id": f"msg_{id(self)}_{self.n}", "model": model or self.model,
                                         "usage": usage, "content": content}})
        for tid, (_, _, result, err) in zip(ids, tools):
            self.entries.append({"type": "user", "timestamp": self._ts(0.2), "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": result, "is_error": err}]}})
            self.chars += len(result)

    def cost_state(self, web_searches=0, helper_usd=0.0):
        """Claude Code's running cost record for this session: the calls at its built-in prices plus
        web search fees and helper calls that have no message in the transcript (side costs)."""
        visible, cache_read = 0.0, {}
        for e in self.entries:
            if e["type"] == "assistant":
                m, u = e["message"]["model"], e["message"]["usage"]
                visible += cost(m, u, BUILTIN) or 0.0
                cache_read[m] = cache_read.get(m, 0) + u["cache_read_input_tokens"]
        fees = web_searches * BUILTIN.get("web_search_per_1k", 0) / 1000
        usage = {m: {"cacheReadInputTokens": cr} for m, cr in cache_read.items()}
        usage[self.model]["webSearchRequests"] = web_searches
        self.entries.append({"type": "cost-state", "totalCostUSD": round(visible + fees + helper_usd, 6),
                             "modelUsage": usage})

    def write(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            for e in self.entries:
                fh.write(json.dumps(e, separators=(",", ":")) + "\n")


def _agent_header(aid, text):
    return f'"{AGENTS[aid]}" (agent id: {aid}, same manager) from Room "{ROOM}" {text}'


def _source(rng, n):
    return "\n".join(f"    line {i}: " + "x" * rng.randint(20, 70) for i in range(n))


def _planner_day(s, day, rng, workers):
    if day == 0:
        s.prompt(f"[{MEMBER}] Ship the checkout refactor this week: split payments out of cart.py, "
                 "keep the API stable, and have every change reviewed.")
    else:
        s.prompt(f"[{MEMBER}] Status? Anything blocked?", gap=60 * 8)
    s.call([("Bash", {"command": f'curl -s "{OFFICE}/api/tasks?room=demo" -H "Authorization: Bearer $T"'},
             json.dumps([{"id": k, "title": f"task {k}", "status": "open"} for k in range(6)]), False)])
    s.call([("Read", {"file_path": "/srv/checkout/cart.py"}, _source(rng, 60), False)])
    for w in workers:
        brief = (f"Day {day + 1}: please take the next payments task, keep commits small, and report back. "
                 + BRIEF)
        s.call([("Bash", {"command": _msg_curl(w) + f" <<'EOF'\n{brief}\nEOF"}, '{"messageId":"m1"}', False)])
    s.call([("Bash", {"command": f'curl -s -X PATCH "{OFFICE}/api/tasks/3" -d \'{{"status":"in_progress"}}\''},
             '{"ok":true}', False)])
    s.call(text=f"Assigned today's tasks to {len(workers)} workers.")
    # workers report back: reply-only turns, read status, answer
    for w in workers:
        s.prompt(_agent_header(w, "Done with my task, tests pass. " + REPORT))
        s.call([("Bash", {"command": f'curl -s "{OFFICE}/api/agents/{w}/sessions?limit=1"'},
                 '{"turns":' + json.dumps(["recent turn"] * 12) + "}", False)])
        s.call(text="Thanks, noted.")


def _worker_day(s, day, rng, wid, planner, flaky):
    s.prompt(_agent_header(planner, f"Day {day + 1}: please take the next payments task, keep commits small, "
                                    "and report back. " + BRIEF))
    f = f"/srv/checkout/payments_{day}_{wid[-1]}.py"
    s.call([("Read", {"file_path": "/srv/checkout/cart.py"}, _source(rng, 80), False)])
    s.call([("Grep", {"pattern": "charge\\(", "path": "/srv/checkout"}, "cart.py:120\ncart.py:188", False)])
    s.call([("Write", {"file_path": f, "content": _source(rng, 40)}, "ok", False)], out=rng.randint(1500, 3000))
    for k in range(rng.randint(4, 7)):  # the real work: edit, test, read the failure, edit again
        s.call([("Edit", {"file_path": f, "old_string": f"step {k}", "new_string": f"step {k + 1}"}, "ok", False)],
               out=rng.randint(600, 2000))
        s.call([("Bash", {"command": f"pytest -q tests/test_payments.py -k case{k}"},
                 "F\n" + _source(rng, 15) if k % 2 == 0 else "12 passed", False)], out=rng.randint(200, 600))
    if flaky:
        # the same failing install, retried twice with nothing changed: waste
        err = "npm ERR! code ERESOLVE\nnpm ERR! Could not resolve dependency: peer react@18"
        for _ in range(3):
            s.call([("Bash", {"command": "npm install --no-audit"}, err, True)])
        # reading the same file again with nothing changed: waste
        s.call([("Read", {"file_path": f}, _source(rng, 40), False)])
        s.call([("Read", {"file_path": f, "offset": 1, "limit": 2000}, _source(rng, 40), False)])
    s.call([("Bash", {"command": f"git add -A && git commit -qm 'payments: step {day + 1}' && git push -q"},
             "", False)])
    # waiting on CI by polling the same command: stall
    for _ in range(rng.randint(3, 7) if flaky else 2):
        s.call([("Bash", {"command": "sleep 120; gh pr checks 42"}, "tests\tpending\t0\thttps://ci/42", False)],
               out=60)
    s.call([("Bash", {"command": "gh pr checks 42"}, "tests\tpass\t3m\thttps://ci/42", False)])
    report = "Done with my task, tests pass. " + REPORT
    s.call([("Bash", {"command": _msg_curl(planner) + f" <<'EOF'\n{report}\nEOF"}, '{"messageId":"m2"}', False)])
    # a self-reminder that only checks usage: monitoring
    s.prompt("[Scheduled message from your own past self] check usage before the next task", gap=90)
    s.call([("Bash", {"command": f'curl -s "{OFFICE}/api/usage"'}, '{"week":0.41}', False)])
    s.call(text="Usage is fine.")


def _reviewer_day(s, day, rng, planner, worker):
    s.prompt(_agent_header(planner, f"Please review {AGENTS[worker]}'s change for day {day + 1}."))
    s.call([("Bash", {"command": "gh pr diff 42"}, _source(rng, 50), False)])
    s.call([("Read", {"file_path": "/srv/checkout/cart.py"}, _source(rng, 80), False)])
    s.call([("Bash", {"command": _msg_curl(worker) + " <<'EOF'\nOne nit: rename charge_card.\nEOF"},
             '{"messageId":"m3"}', False)])
    s.call([("Bash", {"command": _msg_curl(planner) + " <<'EOF'\nReviewed, approved with one nit.\nEOF"},
             '{"messageId":"m4"}', False)])


def write_run(home, now, days=7, seed=7):
    """Write the synthetic run's transcripts and Isomux logs under `home`."""
    rng = random.Random(seed)
    proj = os.path.join(home, ".isomux", "provider-homes", "demo", "claude", "projects", "-srv-checkout")
    logs = os.path.join(home, ".isomux", "logs")
    planner = "agent-demo-planner"
    workers = ["agent-demo-worker-1", "agent-demo-worker-2", "agent-demo-worker-3"]
    start = (now - timedelta(days=days)).replace(hour=8, minute=0, second=0, microsecond=0) + timedelta(days=1)
    # one long session per agent for the week, as agents usually run: context grows day by day
    p = Session("claude-opus-5-5", start, rng)
    ws = [Session("claude-sonnet-5-5", start + timedelta(minutes=20 + i), rng) for i in range(len(workers))]
    r = Session("claude-haiku-5-5", start + timedelta(hours=3), rng)
    for day in range(days - 1):
        for sess in [p, r] + ws:
            sess.t = max(sess.t, start + timedelta(days=day))
        _planner_day(p, day, rng, workers)
        for i, (w, s) in enumerate(zip(workers, ws)):
            _worker_day(s, day, rng, w, planner, flaky=(i == 2))
        _reviewer_day(r, day, rng, planner, workers[day % 3])
        if day == 2:
            r.call([("Bash", {"command": "gh pr view 42"}, "open", False)], model="claude-preview-x")  # unpriced
    sessions = [(planner, "planner", p), ("agent-demo-reviewer", "reviewer", r)]
    sessions += [(w, w[len("agent-demo-"):], s) for w, s in zip(workers, ws)]
    for i, (aid, sid, s) in enumerate(sessions):
        # workers searched the web a little; their helper calls (reading results) cost a few cents
        s.cost_state(web_searches=4 * i, helper_usd=0.02 * i)
        s.write(os.path.join(proj, sid + ".jsonl"))
        os.makedirs(os.path.join(logs, aid), exist_ok=True)
        with open(os.path.join(logs, aid, sid + ".jsonl"), "w") as fh:
            fh.write("{}\n")


def build_demo_report(now=None, days=7):
    """The demo report dict. Nothing outside a temporary folder is read; no network."""
    now = now or datetime.now(timezone.utc)
    agents = {aid: {"name": name, "room": ROOM} for aid, name in AGENTS.items()}
    with tempfile.TemporaryDirectory(prefix="tokensplit-demo-") as home:
        write_run(home, now, days)
        return build_report(home=home, agents=agents, now=now, since=now - timedelta(days=days), label=LABEL)
