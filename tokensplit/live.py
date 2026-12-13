# SPDX-License-Identifier: Apache-2.0
"""`tokensplit watch` (#87): what the agents are doing right now, from the transcripts as they grow.

Each tick reads only the lines appended to each transcript since the last tick (Tail) and feeds them
to the same parser as `report` (attribute.SessionParser). A call is *settled* once the next call of
its session starts: its tool results are in by then, so the waste and stall rules can judge it. The
last call of a session is *pending*: it counts with its tool label, never as waste or stall.

One difference from `report`: a call with only neutral tools (text, ToolSearch, Skill) takes its
label from its turn as the turn stands when the call settles; a later work call in the same turn
does not change it. Use `report` for the numbers of record.

Current state of an agent (rows are per agent: a handoff or /clear starts a new session, same row):
  working       its latest call waits on its own tool call (a long test run, Monitor): no result yet,
                for at most 30 minutes (after that an agent killed mid-tool falls back to the rules below)
  idle          otherwise, no call in the last 5 minutes
  stalled       its last 2 settled calls are stall or waste (repeats with nothing changed)
  working /     otherwise, counting its last 5 calls of the last 5 minutes: working when work, waste
  coordinating  and stall calls are at least coordination and monitoring calls (mixed counts for
                neither); a tie goes to the latest call's side
"Stalls in progress" lists the open stall clusters (2 or more calls) of the stalled agents.

Carry is re-split every tick for every call in the window, with the session's tokens-per-character
rate fitted over all its calls so far, as `report` fits it over the session. Side costs (web search
fees, helper calls) are left out: they come from Claude Code's cumulative cost record, which cannot
be cut to a window, and a resumed session's record restates earlier cost. Spend here is the
transcript's own calls, each counted once.
Standard library only.
"""
import html
import os
import re
import time
from datetime import datetime, timezone

from . import claude_code
from .attribute import (ENTRY_TYPES, ScopeError, SessionParser, call_record, force_bucket, isomux_job, mark_stall,
                        tool_what, turn_labels, turn_sender)
from .carry import fit_tokens_per_char
from .sources import (claude_projects, isomux_logs, load_agents, parse_lines, session_id, session_map,
                      transcript_files)
from .summary import _money
from .waste import WasteTracker
from .words import plural

MINUTE = 60_000
IDLE_MS = 5 * MINUTE        # no call for this long: idle
OPEN_TOOL_MS = 30 * MINUTE  # a tool call waiting longer than this no longer counts as working (agent killed?)
RECENT_MS = 5 * MINUTE      # calls that decide the state; stalls still in progress
RATE_MS = 10 * MINUTE       # spend rate window
STALL_RUN = 2               # settled stall/waste calls in a row: stalled; also the footer's cluster size
STATE_CALLS = 5             # calls that decide working vs coordinating
MAP_REFRESH_S = 300         # Isomux agents and session map
UNKNOWN_REFRESH_S = 30      # sooner when a session appears that the map does not know
WIDTH = 100

_ROUTE = re.compile(r"localhost:4000(/[^\s\"'?#&|;)]*)")
_POST = re.compile(r"(?:-X\s*|--request\s+)(POST|PUT|PATCH|DELETE)\b|(--data|-d\s|--data-binary|-F\s)")
# Office API route shapes the "last" column may show; anything else is "office API".
ROUTE_ROOTS = frozenset("""
    agents api/agents api/tasks api/agent-reference api/memory api/pager api/members-chat api/asks api/users
    api/api-token-inboxes api/rooms api/apps api/cronjobs api/webhooks api/skills api/storage api/usage
    api/members api/office-settings api/audit api/connections api/secret-requests
""".split())
ROUTE_WORDS = frozenset("""
    messages queue abort read-file edit-file diff terminal-command preview-url browser secret-requests
    subscription context scheduled-messages sessions conversation terminal instructions claim done
    reload runs logs memory tasks comments approve deny answer status move revive search
""".split())


def office_route(cmd):
    """'POST /api/agents/:id/messages' for a shell command calling the office API, else None.
    Only known route shapes are shown: other path parts become ':id', the query is dropped, and an
    unknown route is 'office API'."""
    m = _ROUTE.search(cmd)
    if not m:
        return None
    segs = [x for x in m.group(1).strip("/").split("/") if x]
    n = 2 if segs[:1] == ["api"] else 1
    if "/".join(segs[:n]) not in ROUTE_ROOTS:
        return "office API"
    path = segs[:n] + [x if x in ROUTE_WORDS else ":id" for x in segs[n:]]
    verb = _POST.search(cmd)
    method = (verb.group(1) or "POST") if verb else "GET"
    return f"{method} /{'/'.join(path)}"


def last_tool(c):
    """What the call did last: its last tool as in report.json (tool_what), or the office route."""
    for b in reversed(c["tools"]):
        if b.get("name") == "Bash":
            route = office_route(str((b.get("input") or {}).get("command", "")))
            if route:
                return route
        return tool_what(b)
    return "(text)"


class Tail:
    """New complete lines of one transcript since the last read."""

    def __init__(self, path):
        self.path, self.ino, self.offset, self.partial = path, None, 0, b""

    def read(self):
        """Parsed new entries, or None when the file was replaced or truncated (read it again)."""
        st = os.stat(self.path)
        if self.ino is not None and (st.st_ino != self.ino or st.st_size < self.offset):
            return None
        self.ino = st.st_ino
        if st.st_size == self.offset:
            return []
        with open(self.path, "rb") as fh:
            fh.seek(self.offset)
            data = fh.read()
        self.offset += len(data)
        lines = (self.partial + data).split(b"\n")
        self.partial = lines.pop()  # an incomplete last line waits for the next read
        return parse_lines((ln.decode("utf-8", "replace") for ln in lines), ENTRY_TYPES)


class LiveSession:
    """One transcript read incrementally. job: a tokensplit.parallel job tuple."""

    def __init__(self, job, classifier=None, ov=None):
        (self.path, self.is_sub, self.sid, _, _, self.name, self.room, self.housekeeping, self.agent_rule,
         self.fixed_sender, sub_start) = job
        self.classifier, self.ov = classifier, ov
        self.sub_start = self.is_sub if sub_start is None else sub_start
        self._reset()

    def _reset(self):
        self.tail = Tail(self.path)
        self.parser = SessionParser(self.ov, self.classifier, self.sub_start)
        self.tracker = WasteTracker()
        self.done = []  # settled calls, slimmed, in order

    def update(self, keep_from_ms):
        """Read what was appended; settle every call but the last; forget settled calls before keep_from_ms."""
        entries = self.tail.read()
        if entries is None:
            self._reset()
            entries = self.tail.read() or []
        for e in entries:
            self.parser.feed(e)
        self._settle()
        while self.done and self.done[0]["ts"] < keep_from_ms:
            self.done.pop(0)

    def _settle(self):
        p = self.parser
        n = len(p.calls) - 1  # the last call waits for its tool results and the next call
        labels = {}  # id(turn) -> {id(call): label}, once per turn
        for c in p.calls[:max(0, n)]:
            turn = c["turn"]
            if id(turn) not in labels:
                labels[id(turn)] = {id(x): lab for x, lab in zip(turn["calls"], turn_labels(turn))}
            lab = self.tracker.label(c, labels[id(turn)][id(c)], p.results)
            mark_stall(c, lab)
            self.done.append(self._slim(c, lab))
            for b in c["tools"]:
                p.results.pop(b.get("id"), None)
            # the turn still needs each call's tool labels; nothing else of the tools
            c["tools"] = [{"name": b.get("name"), "_label": b["_label"]} for b in c["tools"]]
            p.by_id.pop(c["id"], None)
        if n > 0:
            p.calls = p.calls[n:]
            pending = p.calls[0]
            p.turns = [t for t in p.turns if t is p.cur_turn or any(x is pending for x in t["calls"])]

    def _slim(self, c, lab):
        """What a settled call keeps: enough for call_record and the row."""
        keep = ("id", "ts", "model", "usage", "input_all", "output", "base", "coord_chars", "stall_sig",
                "stall_what", "waste_rules")
        s = {k: c[k] for k in keep if k in c}
        s.update(label=lab, last=last_tool(c), tools=[{"name": b.get("name")} for b in c["tools"]],
                 turn={"trigger": c["turn"]["trigger"], "sender": c["turn"]["sender"]})
        return s

    def records(self, since_ms, until_ms, senders):
        """Call records in [since_ms, until_ms), each with "last", "settled", "open_tool" (a tool call
        still waiting for its result) and "sender" (who causes whom)."""
        tpc, _ = fit_tokens_per_char(self.parser.intervals)  # re-split carry with the latest fit
        out = []
        for s in self.done:
            if since_ms <= s["ts"] < until_ms:
                out.append(self._record(s, s["label"], s["turn"], tpc, s["last"], True, senders))
        if self.parser.calls:
            c = self.parser.calls[-1]
            if since_ms <= c["ts"] < until_ms:
                turn = c["turn"]
                i = next(k for k, x in enumerate(turn["calls"]) if x is c)
                r = self._record(c, turn_labels(turn)[i], turn, tpc, last_tool(c), False, senders)
                r["open_tool"] = any(b.get("id") not in self.parser.results for b in c["tools"])
                out.append(r)
        return out

    def _record(self, c, lab, turn, tpc, last, settled, senders):
        rec = call_record(c, lab, turn, tpc)
        if self.housekeeping:
            force_bucket(rec, "monitoring")
        if self.agent_rule:
            force_bucket(rec, self.agent_rule[1])
        rec.update(last=last, settled=settled, open_tool=False,
                   sender=turn_sender(rec, self.name, self.fixed_sender, senders))
        return rec


WORKING, COORDINATING = ("work", "waste", "stall"), ("coordination", "monitoring")


def agent_state(recs, now_ms):
    """working, idle, stalled or coordinating, from an agent's records (any order); see the module doc."""
    recs = sorted(recs, key=lambda r: r["ts"])
    if recs and recs[-1].get("open_tool") and recs[-1]["ts"] >= now_ms - OPEN_TOOL_MS:
        return "working"
    if not recs or recs[-1]["ts"] < now_ms - IDLE_MS:
        return "idle"
    settled = [r for r in recs if r["settled"]]
    if len(settled) >= STALL_RUN and all(r["label"] in ("stall", "waste") for r in settled[-STALL_RUN:]):
        return "stalled"
    last = [r for r in recs if r["ts"] >= now_ms - RECENT_MS][-STATE_CALLS:]
    w = sum(r["label"] in WORKING for r in last)
    c = sum(r["label"] in COORDINATING for r in last)
    if w == c:
        return "coordinating" if last[-1]["label"] in COORDINATING else "working"
    return "working" if w > c else "coordinating"


class Watch:
    """Keeps a LiveSession per transcript touched in the window and builds frames.

    source "isomux" (home: the folder holding .isomux; token, scope as for report) or "claude_code"
    (claude_dir, default ~/.claude)."""

    def __init__(self, source, minutes=60, home=None, claude_dir=None, token=None, scope="all", overrides=None):
        self.source, self.window_ms = source, minutes * MINUTE
        self.home, self.claude_dir, self.token, self.scope, self.ov = home, claude_dir, token, scope, overrides
        self.sessions = {}  # path -> LiveSession
        self.agents, self.smap, self.mapped_at, self.in_scope = {}, {}, None, None
        self.unknown = set()  # paths whose session the map did not know at the last refresh
        self.retired = []     # ((agent, room), record) of readers dropped while their calls are in the window

    def _agent_rule(self, name, aid=None):
        return self.ov.agent_bucket(name, aid) if self.ov is not None else None

    def _refresh_map(self, now_s):
        token = os.environ.get("ISOMUX_AGENT_TOKEN", "") if self.token is None else self.token
        self.agents = load_agents(token)
        only = set(self.agents) if self.scope == "mine" else None
        if only is not None and not only:
            raise ScopeError("--scope mine needs the office API (set ISOMUX_AGENT_TOKEN); "
                             "office owners can use --scope all")
        self.smap = session_map(self.agents, isomux_logs(self.home), only=only)
        self.in_scope, self.mapped_at = only, now_s
        for f in self.unknown:  # read again under their agent's name if the map knows them now
            if self.sessions.get(f) is not None and self.sessions[f].sid in self.smap:
                del self.sessions[f]
        self.unknown = set()

    def _files(self):
        if self.source == "claude_code":
            return transcript_files([os.path.join(self.claude_dir or claude_code.default_dir(), "projects")])
        return transcript_files(claude_projects(self.home))

    def _job(self, f, is_sub):
        """The job for a new file, or None when it is out of scope."""
        if self.source == "claude_code":
            return claude_code.file_job(f, is_sub, 0, None, self._agent_rule)
        aid = self.smap.get(session_id(f, is_sub))
        if self.in_scope is not None and aid not in self.in_scope:
            return None
        return isomux_job(f, is_sub, aid, self.agents, 0, None, self._agent_rule)

    def discover(self, now_ms=None):
        """Start a reader for each transcript touched in the window that has none; returns how many
        readers there are. Nothing is read yet (tick reads)."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        since_ms = now_ms - self.window_ms
        if self.source == "isomux" and (self.mapped_at is None or now_ms / 1000 - self.mapped_at >= MAP_REFRESH_S):
            self._refresh_map(now_ms / 1000)
        classifier = claude_code.classify_plain_prompt if self.source == "claude_code" else None
        new = [(f, is_sub) for f, is_sub in self._files()
               if f not in self.sessions and f not in self.unknown and _mtime(f) >= since_ms]
        if (self.source == "isomux" and now_ms / 1000 - self.mapped_at >= UNKNOWN_REFRESH_S
                and any(session_id(f, is_sub) not in self.smap for f, is_sub in new)):
            self._refresh_map(now_ms / 1000)  # a session the map does not know yet: probably a new agent
            new = [(f, is_sub) for f, is_sub in self._files() if f not in self.sessions and _mtime(f) >= since_ms]
        for f, is_sub in new:
            if self.source == "isomux" and session_id(f, is_sub) not in self.smap:
                self.unknown.add(f)  # not retried before the next refresh
            job = self._job(f, is_sub)
            if job is not None:
                self.sessions[f] = LiveSession(job, classifier, self.ov)
        return len(self.sessions)

    def tick(self, now_ms=None):
        """Read what changed and return the frame data (see build_frame). Calls at or after now_ms
        (a fixed now in the past, for comparing with `report --until`) are left out."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        since_ms = now_ms - self.window_ms
        self.discover(now_ms)
        senders = {k: v["name"] for k, v in self.agents.items()}
        self.retired = [(k, r) for k, r in self.retired if r["ts"] >= since_ms]
        recs = {}
        for k, r in self.retired:
            recs.setdefault(k, []).append(r)
        for f, s in list(self.sessions.items()):
            key = (s.name, s.room)  # rows per agent: every session and sub-agent file of it adds up
            try:
                s.update(since_ms)
            except OSError:  # deleted: keep what it had already spent in the window
                rs = s.records(since_ms, now_ms, senders)
                self.retired += [(key, r) for r in rs]
                recs.setdefault(key, []).extend(rs)
                del self.sessions[f]
                continue
            rs = s.records(since_ms, now_ms, senders)
            if _mtime(f) < since_ms:  # not written for longer than the window: drop the reader
                self.retired += [(key, r) for r in rs]
                del self.sessions[f]
            recs.setdefault(key, []).extend(rs)
        return build_frame(recs, now_ms, self.window_ms)


def _mtime(path):
    try:
        return os.path.getmtime(path) * 1000
    except OSError:
        return 0


def build_frame(recs, now_ms, window_ms):
    """Frame data from {(agent, room): [records]}: header totals, rows, stalls in progress."""
    rows, office = [], {"cost": 0.0, "tokens": 0.0, "calls": 0, "coord": 0.0, "coord_tok": 0.0}
    stalls = {}
    for (name, room), rs in recs.items():
        if not rs:
            continue
        cost = sum(sum(r["cost"].values()) for r in rs)
        tokens = sum(sum(r["tokens"].values()) for r in rs)
        coord = sum(r["cost"]["coordination"] + r["cost"]["coordination_carry"] for r in rs)
        coord_tok = sum(r["tokens"]["coordination"] + r["tokens"]["coordination_carry"] for r in rs)
        work, work_tok = sum(r["cost"]["work"] for r in rs), sum(r["tokens"]["work"] for r in rs)
        rate = 6 * sum(sum(r["cost"].values()) for r in rs if r["ts"] >= now_ms - RATE_MS)
        latest = max(rs, key=lambda r: r["ts"])
        rows.append({"agent": name, "room": room, "cost": cost, "tokens": tokens, "rate": rate,
                     "work": (work / cost) if cost else (work_tok / tokens if tokens else 0.0),
                     "coord": (coord / cost) if cost else (coord_tok / tokens if tokens else 0.0),
                     "state": agent_state(rs, now_ms),
                     "other": max(0.0, 1 - ((work + coord) / cost if cost else (work_tok + coord_tok) / tokens
                                            if tokens else 1.0)), "last": latest["last"], "last_ts": latest["ts"]})
        office["cost"] += cost
        office["tokens"] += tokens
        office["calls"] += len(rs)
        office["coord"] += coord
        office["coord_tok"] += coord_tok
        for r in rs:
            if r["label"] == "stall" and r.get("stall_sig"):
                cl = stalls.setdefault((name, room, r["stall_sig"]), {"agent": name, "room": room,
                                       "what": r["stall_what"], "count": 0, "cost": 0.0, "first": r["ts"],
                                       "last": r["ts"]})
                cl["count"] += 1
                cl["cost"] += sum(r["cost"].values())
                cl["first"], cl["last"] = min(cl["first"], r["ts"]), max(cl["last"], r["ts"])
    rows.sort(key=lambda r: (-r["cost"], -r["tokens"], r["agent"]))
    stalled = {(r["agent"], r["room"]) for r in rows if r["state"] == "stalled"}
    open_stalls = sorted((c for c in stalls.values() if (c["agent"], c["room"]) in stalled
                          and c["count"] >= STALL_RUN and c["last"] >= now_ms - RECENT_MS),
                         key=lambda c: (-c["cost"], c["agent"]))
    o = office
    o["coord_share"] = (o["coord"] / o["cost"]) if o["cost"] else (o["coord_tok"] / o["tokens"] if o["tokens"] else 0.0)
    return {"now_ms": now_ms, "minutes": window_ms // MINUTE, "rows": rows, "office": o, "stalls": open_stalls,
            "priced": o["cost"] > 0}


def _amount(fr, row):
    return _money(row["cost"]) if fr["priced"] else f"{row['tokens'] / 1e3:,.0f}K tok"


def _ago(fr, ts, short=False):
    m = (fr["now_ms"] - ts) / MINUTE
    return "now" if m < 1 else f"{m:.0f}{'m' if short else ' min'} ago"


def _fit(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def frame_text(fr):
    """The terminal frame (at most WIDTH columns)."""
    o, now = fr["office"], datetime.fromtimestamp(fr["now_ms"] / 1000, timezone.utc).astimezone()
    active = sum(1 for r in fr["rows"] if r["state"] != "idle")
    total = _money(o["cost"]) if fr["priced"] else f"{o['tokens'] / 1e3:,.0f}K tokens"
    lines = [f"tokensplit watch · last {fr['minutes']} min · {now:%H:%M:%S}",
             _fit(f"{total} · {plural(o['calls'], 'model call')} · coordination {100 * o['coord_share']:.0f}% · "
                  f"{active} of {plural(len(fr['rows']), 'agent')} active", WIDTH), ""]
    if not fr["rows"]:
        lines.append(f"No model calls in the last {fr['minutes']} minutes.")
    else:
        lines.append(f"{'Agent':<24} {'Spend':>8} {'Rate/h':>7} {'Work':>5} {'Coord':>5} {'Other':>5}  "
                     f"{'State':<13}Last")
        for r in fr["rows"]:
            who = r["agent"] + (f" ({r['room']})" if r["room"] and r["room"] != "?" else "")
            rate = _money(r["rate"]) if fr["priced"] else "-"
            head = (f"{_fit(who, 24):<24} {_amount(fr, r):>8} {rate:>7} {100 * r['work']:>4.0f}% "
                    f"{100 * r['coord']:>4.0f}% {100 * r['other']:>4.0f}%  {r['state']:<13}")
            lines.append(head + _fit(f"{r['last']} · {_ago(fr, r['last_ts'], short=True)}", WIDTH - len(head)))
    if fr["stalls"]:
        lines += ["", "Stalls in progress:"]
        for c in fr["stalls"]:
            lines.append(_fit(f"  {c['agent']}: {c['what']} repeated {c['count']} times with nothing new, "
                              f"since {_ago(fr, c['first'])}, {_money(c['cost'])}", WIDTH))
    return "\n".join(lines)


def frame_html(fr, every):
    """A page with the same table that reloads itself every `every` seconds."""
    rows = "".join(
        f"<tr><td>{html.escape(r['agent'])}</td><td>{html.escape(r['room'] or '')}</td>"
        f"<td class=n>{html.escape(_amount(fr, r))}</td>"
        f"<td class=n>{html.escape(_money(r['rate']) if fr['priced'] else '-')}</td>"
        f"<td class=n>{100 * r['work']:.0f}%</td><td class=n>{100 * r['coord']:.0f}%</td>"
        f"<td class=n>{100 * r['other']:.0f}%</td>"
        f"<td class={html.escape(r['state'])}>{html.escape(r['state'])}</td>"
        f"<td>{html.escape(r['last'])} <span class=note>({html.escape(_ago(fr, r['last_ts']))})</span></td></tr>"
        for r in fr["rows"]) or f"<tr><td colspan=9>No model calls in the last {fr['minutes']} minutes.</td></tr>"
    stalls = "".join(f"<li>{html.escape(c['agent'])}: {html.escape(c['what'])} repeated {c['count']} times "
                     f"with nothing new, since {html.escape(_ago(fr, c['first']))}, {_money(c['cost'])}</li>"
                     for c in fr["stalls"])
    header = "<br>".join(html.escape(x) for x in frame_text(fr).split("\n")[:2])
    return f"""<!doctype html><meta charset=utf-8><meta http-equiv=refresh content="{int(every)}">
<title>tokensplit watch</title>
<style>body{{font:14px/1.45 system-ui,sans-serif;max-width:1100px;margin:20px auto;padding:0 16px;color:#222}}
table{{border-collapse:collapse;width:100%}} td,th{{padding:4px 6px;border-bottom:1px solid #eee;text-align:left}}
.n{{text-align:right}} .note{{color:#888}} .stalled{{color:#b42318;font-weight:600}} .idle{{color:#888}}
.coordinating{{color:#c4561d}} .working{{color:#1f7a6d}}</style>
<p><b>{header}</b></p>
<table><tr><th>Agent</th><th>Room</th><th class=n>Spend</th><th class=n>Rate/h</th><th class=n>Work</th>
<th class=n>Coord.</th><th class=n>Other</th><th>State</th><th>Last</th></tr>{rows}</table>
{f"<h3>Stalls in progress</h3><ul>{stalls}</ul>" if stalls else ""}
<p class=note>Reloads every {int(every)} s. Settled calls only can be waste or stall; `tokensplit report` gives the numbers of record.</p>
"""


def write_html(fr, every, path):
    tmp = f"{path}.tmp"
    with open(tmp, "w") as fh:
        fh.write(frame_html(fr, every))
    os.replace(tmp, path)  # a browser never reads half a page
