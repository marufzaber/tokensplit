#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Synthetic input at scale for tokensplit (#23). Test-only: not part of the package.

    python3 -I tests/scale/make_scale.py OUT --agents 1000 --calls 1000000 [--source isomux|otel|openai|all]

Writes, under OUT:
  isomux/   a fake HOME: .isomux/logs/<agent>/sessions.json and Claude Code transcripts
            (+ agents.json: the agent list the office API would return)
  otel/     OTLP/JSON files, one trace per agent session
  openai/   OpenAI Agents SDK export lines (JSONL)

Everything is made up and deterministic (fixed seed). Calls are spread over the 7 days before
--now (default: now), so `tokensplit report --days 7` sees all of them.
"""
import argparse, json, os, random, time

MODELS = ["claude-opus-5-5"] * 6 + ["claude-sonnet-5-5"] * 3 + ["claude-haiku-5-5"]
WORK = [("Bash", lambda r: {"command": f"git status && pytest -q tests/test_{r.randrange(50)}.py"}),
        ("Read", lambda r: {"file_path": f"/w/src/mod_{r.randrange(400)}.py"}),
        ("Edit", lambda r: {"file_path": f"/w/src/mod_{r.randrange(400)}.py", "old_string": "a" * 40,
                            "new_string": "b" * 60}),
        ("Grep", lambda r: {"pattern": f"def f{r.randrange(999)}", "path": "/w"}),
        ("Bash", lambda r: {"command": "sleep 60; gh pr checks 7"})]
COORD = [("Bash", lambda r: {"command": 'curl -s localhost:4000/api/tasks -H "Authorization: Bearer $T"'}),
         ("Bash", lambda r: {"command": f'curl -s -X POST localhost:4000/api/agents/agent-{r.randrange(1000):04d}/messages '
                                        '-H "Authorization: Bearer $T" --data-binary "status?"'}),
         ("SendMessage", lambda r: {"to": f"agent-{r.randrange(1000):04d}", "message": "x" * 200})]
LINE = (",", ":")


def _w(fh, obj):
    fh.write(json.dumps(obj, separators=LINE) + "\n")


def plan(agents, calls, rng):
    """[(agent index, session index, calls in session)]: ~calls in total, sessions of 50-400 calls."""
    per_agent = max(1, calls // agents)
    out = []
    for a in range(agents):
        left = per_agent + (1 if a < calls - per_agent * agents else 0)
        s = 0
        while left > 0:
            n = min(left, rng.randint(50, 400))
            out.append((a, s, n))
            left -= n
            s += 1
    return out


def isomux(root, agents, calls, now_ms, seed=1):
    rng = random.Random(seed)
    home = os.path.join(root, "isomux")
    proj = os.path.join(home, ".isomux", "provider-homes", "p1", "claude", "projects", "-w")
    logs = os.path.join(home, ".isomux", "logs")
    os.makedirs(proj, exist_ok=True)
    roster = {f"agent-{a:04d}": {"name": f"Worker {a:04d}", "room": f"Room {a % 40:02d}"} for a in range(agents)}
    sessions = {}
    span = 7 * 86400000
    for a, s, n in plan(agents, calls, rng):
        aid = f"agent-{a:04d}"
        sid = f"s-{a:04d}-{s:03d}"
        sessions.setdefault(aid, []).append(sid)
        t = now_ms - span + rng.randrange(span - n * 2000)
        inp = 8000
        model = rng.choice(MODELS)
        k = 0
        with open(os.path.join(proj, sid + ".jsonl"), "w") as fh:
            for i in range(n):
                if i % 25 == 0:  # a new turn: member, another agent, or a reminder
                    kind = rng.random()
                    if kind < 0.5:
                        text = "[Owner] please continue with the next task " + "z" * rng.randrange(400)
                    elif kind < 0.85:
                        other = rng.randrange(agents)
                        text = (f'"Worker {other:04d}" (agent id: agent-{other:04d}, same manager) from Room '
                                f'"Room {other % 40:02d}" can you check this? ' + "y" * rng.randrange(600))
                    else:
                        text = "[Scheduled message from your own past self] check the build"
                    _w(fh, {"type": "user", "timestamp": "", "message": {"role": "user", "content": text}})
                    inp += len(text) // 2
                name, mk = rng.choice(COORD) if rng.random() < 0.2 else rng.choice(WORK)
                k += 1
                tid = f"t{k}"
                if rng.random() < 0.05:  # context reset (compaction)
                    inp = 9000
                inp += rng.randrange(200, 3000)
                ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((t + i * 2000) / 1000)) + ".000Z"
                u = {"input_tokens": 3, "cache_read_input_tokens": inp - 1500, "cache_creation_input_tokens": 1497,
                     "output_tokens": rng.randrange(50, 1500),
                     "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1497}}
                content = [{"type": "tool_use", "id": tid, "name": name, "input": mk(rng)}]
                if rng.random() < 0.3:
                    content.insert(0, {"type": "text", "text": "Checking the next step. " * rng.randrange(1, 6)})
                _w(fh, {"type": "assistant", "timestamp": ts,
                        "message": {"id": f"m-{sid}-{i}", "model": model, "usage": u, "content": content}})
                if i % 2 == 0:  # Claude Code also logs requests and titles: lines the report never reads
                    _w(fh, {"type": "api-request", "requestId": f"r-{sid}-{i}", "body": "q" * rng.randrange(500, 3000)})
                result = "ok " * rng.randrange(20, 800)
                _w(fh, {"type": "user", "timestamp": ts, "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": tid, "content": result,
                     "is_error": rng.random() < 0.03}]}})
            if rng.random() < 0.8:
                _w(fh, {"type": "cost-state", "totalCostUSD": 0.0, "modelUsage": {}})
    for aid, sids in sessions.items():
        d = os.path.join(logs, aid)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "sessions.json"), "w") as fh:
            json.dump({sid: {} for sid in sids}, fh)
    with open(os.path.join(root, "isomux", "agents.json"), "w") as fh:
        json.dump(roster, fh)
    return home


def _av(v):
    return {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}


def otel(root, agents, calls, now_ms, seed=2, per_file=25):
    """One trace per session: a runner span, one agent span, and per call a chat span plus a tool span.
    A call in 20 is a hand-off to another agent. per_file sessions go to one JSON-lines file."""
    rng = random.Random(seed)
    out = os.path.join(root, "otel")
    os.makedirs(out, exist_ok=True)
    span = 7 * 86400000
    batch, nfile = [], 0

    fh = None

    def flush():  # one OTLP export request per line (JSON lines), like a collector's file exporter
        nonlocal batch, fh, nfile
        if batch:
            if fh is None:
                fh = open(os.path.join(out, f"traces-{nfile:05d}.jsonl"), "w")
                nfile += 1
            _w(fh, {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": _av("scale")}]},
                                       "scopeSpans": [{"scope": {"name": "scale"}, "spans": batch}]}]})
            batch = []

    for ti, (a, s, n) in enumerate(plan(agents, calls, rng)):
        tid = f"{ti:032x}"
        t0 = (now_ms - span + rng.randrange(span - n * 2000)) * 1_000_000
        k = [0]

        def sp(name, start, end, parent, **attrs):
            k[0] += 1
            sid = f"{ti:08x}{k[0]:08x}"
            batch.append({"traceId": tid, "spanId": sid, "parentSpanId": parent or "", "name": name,
                          "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
                          "attributes": [{"key": key.replace("__", "."), "value": _av(v)} for key, v in attrs.items()]})
            return sid

        end = t0 + n * 2_000_000_000
        run = sp("invoke_workflow scale", t0, end, None, gen_ai__operation__name="invoke_workflow")
        ag = sp(f"invoke_agent worker-{a:04d}", t0, end, run, gen_ai__operation__name="invoke_agent",
                gen_ai__agent__name=f"worker-{a:04d}")
        model = rng.choice(MODELS)
        for i in range(n):
            c0 = t0 + i * 2_000_000_000
            sp(f"chat {model}", c0, c0 + 900_000_000, ag, gen_ai__operation__name="chat",
               gen_ai__request__model=model, gen_ai__usage__input_tokens=rng.randrange(2000, 90000),
               gen_ai__usage__output_tokens=rng.randrange(50, 1500),
               gen_ai__input__messages="m" * rng.randrange(100, 1500))
            if i % 20 == 19:
                other = rng.randrange(agents)
                sp("execute_tool transfer", c0 + 950_000_000, c0 + 990_000_000, ag,
                   gen_ai__operation__name="execute_tool", gen_ai__tool__name=f"transfer_to_worker_{other:04d}",
                   gen_ai__transfer__mode="pass_control", gen_ai__transfer__target__name=f"worker-{other:04d}")
            else:
                sp("execute_tool search", c0 + 950_000_000, c0 + 990_000_000, ag,
                   gen_ai__operation__name="execute_tool", gen_ai__tool__name="search",
                   gen_ai__tool__call__result="r" * rng.randrange(100, 1500))
        flush()
        if (ti + 1) % per_file == 0 and fh is not None:
            fh.close()
            fh = None
    if fh is not None:
        fh.close()
    return out


def openai(root, agents, calls, now_ms, seed=3, per_file=25):
    """OpenAI Agents SDK export lines: per session a trace, an agent span, per call a generation and
    a function span; a call in 20 is a handoff."""
    rng = random.Random(seed)
    out = os.path.join(root, "openai")
    os.makedirs(out, exist_ok=True)
    span = 7 * 86400000
    fh, nfile = None, 0

    def iso(ms):
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms / 1000)) + f".{int(ms % 1000):03d}000+00:00"

    for ti, (a, s, n) in enumerate(plan(agents, calls, rng)):
        if ti % per_file == 0:
            if fh:
                fh.close()
            fh = open(os.path.join(out, f"export-{nfile:05d}.jsonl"), "w")
            nfile += 1
        tid = f"trace_{ti:08x}"
        t0 = now_ms - span + rng.randrange(span - n * 2000)
        _w(fh, {"object": "trace", "id": tid, "workflow_name": "scale", "group_id": None, "metadata": None})
        k = [0]

        def sp(data, start, end, parent):
            k[0] += 1
            sid = f"span_{ti:08x}_{k[0]}"
            _w(fh, {"object": "trace.span", "id": sid, "trace_id": tid, "parent_id": parent,
                    "started_at": iso(start), "ended_at": iso(end), "span_data": data, "error": None})
            return sid

        name = f"worker-{a:04d}"
        ag = sp({"type": "agent", "name": name, "handoffs": [], "tools": [], "output_type": "str"},
                t0, t0 + n * 2000, None)
        model = rng.choice(MODELS)
        for i in range(n):
            c0 = t0 + i * 2000
            sp({"type": "generation", "input": [{"role": "user", "content": "m" * rng.randrange(100, 1500)}],
                "output": [{"content": "o" * 50}], "model": model, "model_config": {},
                "usage": {"input_tokens": rng.randrange(2000, 90000), "output_tokens": rng.randrange(50, 1500)}},
               c0, c0 + 900, ag)
            if i % 20 == 19:
                other = rng.randrange(agents)
                sp({"type": "handoff", "from_agent": name, "to_agent": f"worker-{other:04d}"}, c0 + 950, c0 + 990, ag)
            else:
                sp({"type": "function", "name": "search", "input": "q", "output": "r" * rng.randrange(100, 1500)},
                   c0 + 950, c0 + 990, ag)
    if fh:
        fh.close()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out")
    ap.add_argument("--agents", type=int, default=1000)
    ap.add_argument("--calls", type=int, default=1_000_000)
    ap.add_argument("--source", choices=["isomux", "otel", "openai", "all"], default="all")
    ap.add_argument("--now", type=int, help="epoch ms (default: now)")
    a = ap.parse_args()
    now_ms = a.now or int(time.time() * 1000)
    for name, fn in (("isomux", isomux), ("otel", otel), ("openai", openai)):
        if a.source in (name, "all"):
            t = time.time()
            fn(a.out, a.agents, a.calls, now_ms)
            print(f"{name}: {time.time() - t:.1f}s", flush=True)


if __name__ == "__main__":
    main()
