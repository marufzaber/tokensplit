# SPDX-License-Identifier: Apache-2.0
"""`tokensplit demo --live` (#105): a made-up team of agents that keeps working, so `watch` and
`check` have something to show without any data of your own.

It writes a Claude Code agent team into a folder (a lead session and four teammates, the layout
Claude Code uses), with the last 20 minutes of history ending now, then keeps appending calls in
real time until Ctrl-C or the time limit. Read it with the plain Claude Code source:

    tokensplit watch --claude-code DIR --every 5
    tokensplit check --claude-code DIR --config DIR/tokensplit.json --hours 1

The agents: the lead ("main") hands out work and coordinates too much; Worker 1 and Worker 2 do
real work (edit, test); Worker 3 polls CI with the same command and gets the same answer (a stall);
the Reviewer reviews in bursts and is idle in between. Standard library only; nothing is read.
"""
import itertools
import json
import os
import random
import time
from datetime import datetime, timedelta, timezone

from .demo import Session, _source

TEAM = "checkout"
PROJECT = "-srv-checkout"           # Claude Code's folder name for cwd /srv/checkout
LEAD_SID = "6f1c0d2e-demo-live-lead"
LEAD_ID = "team-lead"               # how teammates address the lead
HISTORY_MIN = 20
TICK_S = 2                          # how often the writer looks for agents due to act
BRIEF = ("Take the next payments step: move one function from cart.py into payments.py behind the same "
         "API, add a test, keep the commit small, then tell me.")

# Budget for the demo's `check`: some limits are over by design (the lead's coordination, the stall).
BUDGET = {"budget": {"hour_usd": 50, "max_coordination": 0.6, "stalls": True,
                     "agent": {"main": {"max_coordination": 0.5}, "Worker 1": {"hour_usd": 20}}}}


class _Session(Session):
    """demo.Session, but every entry is written at the time the agent acts (no gap)."""

    def prompt(self, text, gap=0):
        super().prompt(text, gap=0)

    def call(self, tools=(), text=None, out=None, model=None, gap=0):
        super().call(tools, text=text, out=out, model=model, gap=0)


def _msg(sender, text):
    return f'<teammate-message teammate_id="{sender}">\n{text}\n</teammate-message>'


def _lead(s, rng, workers):
    """Hands out steps, asks for status, answers every report: mostly coordination."""
    s.prompt("Ship the checkout refactor today: split payments out of cart.py with a small team.")
    for step in itertools.count(1):
        yield lambda: s.call([("Read", {"file_path": "/srv/checkout/PLAN.md"}, _source(rng, 30), False)])
        for w in workers:
            yield lambda w=w: s.call([("SendMessage", {"to": w, "message": f"Step {step}: {BRIEF}"},
                                       "sent", False)])
        for w in workers[:2]:
            yield lambda w=w: (s.prompt(_msg(w, f"Step {step} done, tests pass. Moved one more function."), gap=0),
                               s.call([("SendMessage", {"to": w, "message": "Thanks. Anything blocking?"},
                                        "sent", False)]))
        yield lambda: s.call([("SendMessage", {"to": "Worker 3", "message": "Is CI green yet?"}, "sent", False)])
        yield lambda: s.call(text="Status: two steps in review, CI pending on one.")


def _worker(s, rng, name, n):
    """Edits and runs tests: real work, with a short report to the lead after each step."""
    s.prompt(_msg(LEAD_ID, f"Step 1: {BRIEF}"))
    f = f"/srv/checkout/payments_{n}.py"
    yield lambda: s.call([("Read", {"file_path": "/srv/checkout/cart.py"}, _source(rng, 60), False)])
    for k in itertools.count():
        yield lambda k=k: s.call([("Edit", {"file_path": f, "old_string": f"v{k}", "new_string": f"v{k + 1}"},
                                   "ok", False)], out=rng.randint(500, 1500))
        failed = rng.random() < 0.4
        yield lambda k=k, failed=failed: s.call([("Bash", {"command": f"pytest -q tests/test_payments.py -k c{k}"},
                                                  "F\n" + _source(rng, 8) if failed else "14 passed", False)])
        if k % 4 == 3:
            yield lambda k=k: s.call([("SendMessage", {"to": LEAD_ID, "message": f"Step done ({k + 1} edits)."},
                                       "sent", False)])


def _stalled(s, rng):
    """Polls CI with the same command and gets the same answer: a stall."""
    s.prompt(_msg(LEAD_ID, "Push your step and wait for CI before the next one."))
    yield lambda: s.call([("Bash", {"command": "git push -q"}, "", False)])
    while True:
        yield lambda: s.call([("Bash", {"command": "sleep 60; gh pr checks 42"},
                               "tests\tpending\t0\thttps://ci.example/42", False)], out=40)


def _reviewer(s, rng):
    """Reviews in bursts; idle in between."""
    for k in itertools.count(1):
        yield lambda k=k: (s.prompt(_msg(LEAD_ID, f"Please review change {k}."), gap=0),
                           s.call([("Bash", {"command": f"gh pr diff {40 + k}"}, _source(rng, 40), False)]))
        yield lambda: s.call([("Read", {"file_path": "/srv/checkout/payments.py"}, _source(rng, 50), False)])
        yield lambda k=k: s.call([("SendMessage", {"to": LEAD_ID, "message": f"Change {k}: approved."},
                                   "sent", False)])
        yield "idle"


class _Agent:
    def __init__(self, name, path, session, actions, pace_s, idle_s=0):
        self.name, self.path, self.s, self.actions = name, path, session, actions
        self.pace_s, self.idle_s = pace_s, idle_s
        self.next_at, self.flushed = None, 0

    def act(self, at):
        """Run the next action at time `at`; returns when the agent acts next."""
        self.s.t = at
        a = next(self.actions)
        if a == "idle":
            return at + timedelta(seconds=self.idle_s)
        a()
        return at + timedelta(seconds=self.pace_s)

    def flush(self):
        new = self.s.entries[self.flushed:]
        if new:
            with open(self.path, "a") as fh:
                for e in new:
                    fh.write(json.dumps(e, separators=(",", ":")) + "\n")
            self.flushed = len(self.s.entries)


class LiveOffice:
    """The made-up team under `root` (a folder with Claude Code's layout: root/projects/...)."""

    def __init__(self, root, now=None, history_min=HISTORY_MIN, seed=11):
        now = now or datetime.now(timezone.utc)
        self.root = root
        rng = random.Random(seed)
        proj = os.path.join(root, "projects", PROJECT)
        subs = os.path.join(proj, LEAD_SID, "subagents")
        os.makedirs(subs, exist_ok=True)
        start = now - timedelta(minutes=history_min)
        workers = ["Worker 1", "Worker 2", "Worker 3", "Reviewer"]

        def session(model, minutes):
            return _Session(model, start + timedelta(minutes=minutes), rng)

        def teammate(name, n):
            path = os.path.join(subs, f"agent-{n}.jsonl")
            with open(path[:-len(".jsonl")] + ".meta.json", "w") as fh:
                json.dump({"agentType": "general-purpose", "teamName": TEAM, "name": name}, fh)
            return path

        lead = session("claude-opus-5-5", 0)
        w1, w2, w3 = (session("claude-sonnet-5-5", 1 + i) for i in range(3))
        rv = session("claude-haiku-5-5", 1)
        self.agents = [
            _Agent("main", os.path.join(proj, LEAD_SID + ".jsonl"), lead, _lead(lead, rng, workers), 25),
            _Agent("Worker 1", teammate("Worker 1", 1), w1, _worker(w1, rng, "Worker 1", 1), 20),
            _Agent("Worker 2", teammate("Worker 2", 2), w2, _worker(w2, rng, "Worker 2", 2), 30),
            _Agent("Worker 3", teammate("Worker 3", 3), w3, _stalled(w3, rng), 45),
            _Agent("Reviewer", teammate("Reviewer", 4), rv, _reviewer(rv, rng), 15, idle_s=9 * 60),
        ]
        for a in self.agents:
            open(a.path, "w").close()
            a.next_at = a.s.t
        with open(os.path.join(root, "tokensplit.json"), "w") as fh:
            json.dump(BUDGET, fh, indent=1)
        self.step(now)  # the history, written at once

    def step(self, now):
        """Let every agent that is due act, up to `now`, and append what they wrote."""
        for a in self.agents:
            while a.next_at <= now:
                a.next_at = a.act(a.next_at)
            a.flush()


def run(root, minutes, out=print, sleep=None, clock=None):
    """Write the office into `root` and keep it running for `minutes` (Ctrl-C stops it sooner)."""
    sleep = sleep or time.sleep
    clock = clock or (lambda: datetime.now(timezone.utc))
    office = LiveOffice(root, clock())
    cfg = os.path.join(root, "tokensplit.json")
    out(f"tokensplit demo --live: a made-up team of agents is working in {root}")
    out("In another terminal:")
    out(f"  tokensplit watch --claude-code {root} --every 5")
    out(f"  tokensplit check --claude-code {root} --config {cfg} --hours 1")
    out(f"Stops after {minutes} minutes, or press Ctrl-C. The folder stays; delete it when you are done.")
    end = clock() + timedelta(minutes=minutes)
    try:
        while clock() < end:
            sleep(TICK_S)
            office.step(clock())
    except KeyboardInterrupt:
        pass
    out("tokensplit demo --live: stopped.")
    return office
