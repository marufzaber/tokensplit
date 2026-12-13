# SPDX-License-Identifier: Apache-2.0
"""`tokensplit watch` (#87, #96): what the agents are doing right now, from the transcripts or traces as they grow.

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
rate fitted over all its calls so far, as `report` fits it over the session.

Tool side costs (web search fees, helper calls; #96) are computed per session as `report` does
(tokensplit.sidecosts): Claude Code's latest cost record against the calls it covers, spread over
those calls by their cost. They show in the header, outside the percentages, as of each session's
latest record. A session's older files (sub-agents that ended before the window) are read too, for
the record. A resumed session's record restates earlier cost: it does not match the transcript, so
the session counts as unverified and nothing is added.

Trace sources (#96, TraceWatch): OpenTelemetry OTLP/JSON and OpenAI Agents SDK files, read the same
way (new lines only; a single-document file is read whole again when it changes). Spans are kept per
trace while any span of the trace starts or ends in the window, and labelled with tokensplit.otel's
rules, so `--once --now` matches `report`. A trace that gained only model calls and tools of runs
already known gets just those labelled (otel.Run), so a long run costs little per tick; anything
else (an agent span, a hand-off, a new run) labels the trace again from all its spans. SDKs export a span when it
ends, so an agent's calls arrive before its agent span: until it does, they count under "agent run
in progress" (one row per room, with the number of runs when there are several), shown as working
for at most 30 minutes after its latest call, like an open tool call (a killed program never sends it).
Waste and stall are not measured from traces, so trace agents are never stalled. `record --watch`
prints the same frame to stderr while the command runs.

Standard library only.
"""
import collections
import html
import json
import os
import re
import time
from datetime import datetime, timezone

from . import claude_code, openai_agents, otel
from .attribute import (ENTRY_TYPES, ScopeError, SessionParser, call_record, force_bucket, isomux_job, mark_stall,
                        tool_what, turn_labels, turn_sender)
from .carry import fit_tokens_per_char
from .pricing import BUILTIN, cost
from .sidecosts import Session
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


class LineTail:
    """New complete lines of one file since the last read. Bytes are split on newlines before they
    are decoded, so a character split across two reads stays whole."""

    def __init__(self, path):
        self.path, self.ino, self.offset, self.partial = path, None, 0, b""

    def read_lines(self):
        """New complete lines (str), or None when the file was replaced or truncated (read it again)."""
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
        return [ln.decode("utf-8", "replace") for ln in lines]


class Tail(LineTail):
    """New complete transcript entries since the last read."""

    def read(self):
        """Parsed new entries, or None when the file was replaced or truncated (read it again)."""
        lines = self.read_lines()
        return None if lines is None else parse_lines(lines, ENTRY_TYPES)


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
        self.done = []    # settled calls, slimmed, in order
        self.ledger = []  # every settled call, for side costs: (seq, ts, cost at built-in prices, model, cache reads)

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
            self.ledger.append(_ledger(c))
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
                "stall_what", "waste_rules", "seq")
        s = {k: c[k] for k in keep if k in c}
        s.update(label=lab, last=last_tool(c), tools=[{"name": b.get("name")} for b in c["tools"]],
                 turn={"trigger": c["turn"]["trigger"], "sender": c["turn"]["sender"]})
        return s

    def side_totals(self, totals, since_ms, until_ms):
        """Add this file's calls and cost record to `totals` (a sidecosts.Session of its session) the way
        `report` does (attribute.parse_session)."""
        p = self.parser
        if not self.is_sub:
            totals.set_state(p.cost_state, p.cost_state_ts)
        for seq, ts, builtin, model, cr in self.ledger + [_ledger(c) for c in p.calls[-1:]]:
            usage, in_window = {"cache_read_input_tokens": cr}, since_ms <= ts < until_ms
            if self.is_sub:
                totals.add_sub_call(ts, model, usage, builtin, in_window)
            else:
                totals.add_call(model, usage, builtin, in_window, covered=seq < p.cost_state_calls)

    def covers(self, rec, cover_ts):
        """True when the session's latest cost record covers call record `rec` (see tokensplit.sidecosts)."""
        if self.is_sub:
            return cover_ts is not None and rec["ts"] <= cover_ts
        return rec["seq"] < self.parser.cost_state_calls

    def records(self, since_ms, until_ms, senders):
        """Call records in [since_ms, until_ms), each with "last", "settled", "open_tool" (a tool call
        still waiting for its result), "sender" (who causes whom), "seq" and "builtin" (its cost at
        built-in prices, for side costs)."""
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
        rec.update(last=last, settled=settled, open_tool=False, seq=c["seq"], side=0.0,
                   builtin=cost(c["model"], c["usage"], BUILTIN) or 0.0,
                   sender=turn_sender(rec, self.name, self.fixed_sender, senders))
        return rec


def _ledger(c):
    model = c["model"]
    cr = (c["usage"].get("cache_read_input_tokens", 0) or 0) if model and model != "<synthetic>" else 0
    return c["seq"], c["ts"], cost(model, c["usage"], BUILTIN) or 0.0, model, cr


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
        """Start a reader for each transcript touched in the window that has none, and for every other
        file of the same session (its cost record or its sub-agents' calls count for side costs);
        returns how many readers there are. Nothing is read yet (tick reads)."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        since_ms = now_ms - self.window_ms
        if self.source == "isomux" and (self.mapped_at is None or now_ms / 1000 - self.mapped_at >= MAP_REFRESH_S):
            self._refresh_map(now_ms / 1000)
        classifier = claude_code.classify_plain_prompt if self.source == "claude_code" else None
        new = self._new_files(since_ms)
        if (self.source == "isomux" and now_ms / 1000 - self.mapped_at >= UNKNOWN_REFRESH_S
                and any(session_id(f, is_sub) not in self.smap for f, is_sub in new)):
            self._refresh_map(now_ms / 1000)  # a session the map does not know yet: probably a new agent
            new = self._new_files(since_ms)
        for f, is_sub in new:
            if self.source == "isomux" and session_id(f, is_sub) not in self.smap:
                self.unknown.add(f)  # not retried before the next refresh
            job = self._job(f, is_sub)
            if job is not None:
                self.sessions[f] = LiveSession(job, classifier, self.ov)
        return len(self.sessions)

    def _new_files(self, since_ms):
        files = [(f, is_sub, _mtime(f)) for f, is_sub in self._files()
                 if f not in self.sessions and f not in self.unknown]
        sids = {s.sid for s in self.sessions.values()} | {session_id(f, is_sub) for f, is_sub, m in files
                                                          if m >= since_ms}
        return [(f, is_sub) for f, is_sub, m in files if m >= since_ms or session_id(f, is_sub) in sids]

    def tick(self, now_ms=None):
        """Read what changed and return the frame data (see build_frame). Calls at or after now_ms
        (a fixed now in the past, for comparing with `report --until`) are left out."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        since_ms = now_ms - self.window_ms
        self.discover(now_ms)
        senders = {k: v["name"] for k, v in self.agents.items()}
        self.retired = [(k, r) for k, r in self.retired if r["ts"] >= since_ms]
        live, gone = {}, []  # path -> records; readers of deleted files
        for f, s in list(self.sessions.items()):
            try:
                s.update(since_ms)
            except OSError:  # deleted: keep what it had already spent in the window
                gone.append(f)
            live[f] = s.records(since_ms, now_ms, senders)
        side, unverified = self._side_costs(live, since_ms, now_ms)
        recs = {}
        for k, r in self.retired:
            recs.setdefault(k, []).append(r)
        stale = self._stale_sessions(since_ms)
        for f, rs in live.items():
            s = self.sessions[f]
            key = (s.name, s.room)  # rows per agent: every session and sub-agent file of it adds up
            recs.setdefault(key, []).extend(rs)
            if f in gone or s.sid in stale:  # deleted, or the session not written for longer than the window
                self.retired += [(key, r) for r in rs]
                del self.sessions[f]
        return build_frame(recs, now_ms, self.window_ms, {"cost": side, "unverified": unverified}
                           if self.source in ("isomux", "claude_code") else None)

    def _side_costs(self, live, since_ms, now_ms):
        """Set each record's "side" (its share of its session's tool side cost) as `report` computes it
        (tokensplit.sidecosts); returns (side cost of the new records, sessions with calls in the window
        but no record that matches them). Retired records keep the share they had."""
        by_sid = collections.defaultdict(list)
        for f in live:
            by_sid[self.sessions[f].sid].append(f)
        side, unverified = 0.0, 0
        for sid, files in by_sid.items():
            totals = Session()
            for f in files:
                self.sessions[f].side_totals(totals, since_ms, now_ms)
            if not totals.in_window:
                continue
            r = totals.rate(BUILTIN.get("web_search_per_1k", 0))
            if r is None:
                unverified += 1
                continue
            for f in files:
                s = self.sessions[f]
                for rec in live[f]:
                    if s.covers(rec, totals.cover_ts):
                        rec["side"] = rec["builtin"] * r[0]
                        side += rec["side"]
        side += sum(r.get("side", 0.0) for _, r in self.retired)
        return side, unverified

    def _stale_sessions(self, since_ms):
        """Session ids none of whose files was written in the window: their readers can go."""
        fresh = collections.defaultdict(bool)
        for f, s in self.sessions.items():
            fresh[s.sid] |= _mtime(f) >= since_ms
        return {sid for sid, ok in fresh.items() if not ok}


_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def trace_tool(name):
    """A trace tool name for the "last" column: an identifier (a function name), "handoff" for an
    OpenAI Agents SDK hand-off, else "tool", so a name can never carry free text into the frame."""
    name = str(name or "")
    if name.startswith("handoff to "):
        return "handoff"
    return _fit(name, 40) if _TOOL_NAME.match(name) else "tool"


class TraceFile:
    """One trace file read incrementally: JSON lines are tailed; a file holding one JSON document
    (not JSON lines) is read whole again whenever it changes."""

    def __init__(self, path):
        self.path, self.tail, self.whole, self.sig, self.gave_whole = path, LineTail(path), None, None, False

    def read(self):
        """(items, reset): the parsed new documents or records; reset is True when everything this
        file gave before must be dropped first (truncated, replaced, or a whole document rewritten)."""
        if self.whole is None:  # decided from the first complete line
            with open(self.path, "rb") as fh:
                first = fh.readline()
            if not first.endswith(b"\n"):  # a first line being written, or one document without a newline
                return self._read_whole()
            self.whole = first.strip() in (b"{", b"[") or not _parses(first)  # pretty-printed: one document
        if self.whole:
            return self._read_whole()
        lines = self.tail.read_lines()
        reset = lines is None or self.gave_whole
        if lines is None:
            self.tail = LineTail(self.path)
            lines = self.tail.read_lines()
        self.gave_whole = False
        items = []
        for ln in lines:
            if ln.strip():
                try:
                    items += _unwrap(json.loads(ln))
                except ValueError:
                    pass
        return items, reset

    def _read_whole(self):
        st = os.stat(self.path)
        sig = (st.st_ino, st.st_size, st.st_mtime_ns)
        if sig == self.sig:
            return [], False
        with open(self.path, "rb") as fh:
            text = fh.read().decode("utf-8", "replace")
        try:
            doc = json.loads(text)
        except ValueError:
            return [], False  # caught mid-write: read it again next time
        self.sig, self.gave_whole = sig, True
        return _unwrap(doc), True


def _parses(line):
    try:
        json.loads(line)
        return True
    except ValueError:
        return False


def _unwrap(doc):
    """The documents or records in one parsed JSON value, as the report's loaders read a file: an
    OpenAI Agents export may be a list or {"data": [...]}."""
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict) and "resourceSpans" not in doc and "object" not in doc:
        return doc.get("data") or doc.get("items") or [doc]
    return [doc]


class TraceWatch:
    """Keeps the spans of the traces active in the window and builds frames, for trace files:
    kind "otel" (OTLP/JSON) or "openai_agents" (the OpenAI Agents SDK export). The rules are
    tokensplit.otel's, so `watch --once --now T` matches `report` on the same files."""

    def __init__(self, paths, kind="otel", minutes=60, overrides=None):
        self.paths, self.kind, self.window_ms, self.ov = list(paths), kind, minutes * MINUTE, overrides
        otel._files(self.paths)  # a missing path fails now, as for report
        self.readers = {}     # path -> TraceFile
        self.spans = {}       # trace id -> {key: (path, span)}; OpenAI Agents: key = span id, the latest record wins
        self.workflows = {}   # trace id -> workflow name (OpenAI Agents SDK)
        self.calls = {}       # trace id -> call records (otel.calls_from_spans), for the traces as read
        self.dirty = set()
        self.latest = {}      # trace id -> the latest start or end of its spans (ns)
        self.state = {}       # trace id -> OTel trace labelled so far: {"tr", "runs", "recs", "orphans"}
        self.new = {}         # trace id -> spans added since the last tick, in order (OTel)
        self.full = set()     # traces to label again from all their spans
        self.n = 0

    def discover(self, now_ms=None):
        """Start a reader for each trace file written in the window; returns how many there are."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        files = []
        for path in self.paths:  # checked when watch started; one deleted since is skipped
            try:
                files += otel._files([path])
            except otel.OtelError:
                pass
        for f in files:
            if f not in self.readers and _mtime(f) >= now_ms - self.window_ms:
                self.readers[f] = TraceFile(f)
        return len(self.readers)

    def _drop_file(self, path):
        for tid, spans in self.spans.items():
            for sid in [k for k, (p, _) in spans.items() if p == path]:
                del spans[sid]
                self.dirty.add(tid)
                self.full.add(tid)
            self.latest[tid] = max((max(sp["start"], sp["end"]) for _, sp in spans.values()), default=0)

    def _keep(self, path, key, sp):
        spans = self.spans.setdefault(sp["trace"], {})
        spans.pop(key, None)  # the last record of a span goes last, as in report
        spans[key] = (path, sp)
        self.latest[sp["trace"]] = max(self.latest.get(sp["trace"], 0), sp["start"], sp["end"])
        self.dirty.add(sp["trace"])
        self.new.setdefault(sp["trace"], []).append(sp)

    def _add(self, path, item):
        if self.kind == "otel":
            for sp in otel.doc_spans(item, collections.Counter()):
                self.n += 1  # every copy counts, as in report (an exporter's retry can repeat a span)
                self._keep(path, self.n, sp)
        elif isinstance(item, dict) and item.get("object") == "trace":
            self.workflows[item.get("id")] = item.get("workflow_name")
            self.dirty.add(item.get("id"))
        elif isinstance(item, dict) and item.get("object") == "trace.span" and isinstance(item.get("span_data"), dict):
            sp = openai_agents.item_span(item)
            self.n += 1
            self._keep(path, sp["id"] or self.n, sp)

    def _calls(self, tid):
        """The call records of trace tid as its spans stand: the new calls and tools of an OTel trace's
        known runs are labelled alone (a long run grows by a few calls per tick); anything else labels
        the whole trace again."""
        new = self.new.pop(tid, [])
        if not (self.kind == "otel" and tid not in self.full and tid in self.state and self._grow(tid, new)):
            self._label(tid)
        self.full.discard(tid)
        st = self.state[tid]
        return [st["recs"][key][id(c)] for key, run in st["runs"].items() for c in run.calls]

    def _record(self, run, c):
        rec = run.record(c)
        otel.apply_agent_rule(rec, self.ov)
        return rec

    def _label(self, tid):
        """Label every call of the trace from all its spans (otel.trace_runs, as report does)."""
        spans = [sp for _, sp in self.spans.get(tid, {}).values()]
        if self.kind == "openai_agents":  # finish_spans sets rooms and hand-off parents: on copies
            spans = openai_agents.finish_spans([dict(sp) for sp in spans], self.workflows)
        tr = otel._Trace(spans)
        runs = otel.trace_runs(tr, tid, spans, self.ov, open_runs=True)
        self.state[tid] = {"tr": tr, "runs": runs, "recs": {k: {id(c): self._record(r, c) for c in r.calls}
                                                            for k, r in runs.items()},
                           "orphans": {sp["parent"] for sp in spans if sp["parent"] and sp["parent"] not in tr.by_id}}

    def _grow(self, tid, new):
        """Add new spans to an OTel trace's known runs; False when the trace must be labelled again: a
        span that is not a model call or tool and may change a run (an agent, workflow or plan span, or
        the missing parent of spans already in), a pass_control hand-off (who started an agent), a span
        id seen before, a new run, a run labelled by its agent span's usage, or a run without an agent
        span that gains a first call (its room comes from its first call)."""
        st = self.state[tid]
        tr, orphans, changed = st["tr"], st["orphans"], {}
        for sp in new:
            if sp["id"] in tr.by_id or sp["id"] in orphans:
                return False
            op = otel._op(sp)
            model = op in otel.INFERENCE
            if not model and op != "execute_tool" and (op.startswith("invoke_") or op == "plan"):
                return False
            if op == "execute_tool" and sp["attrs"].get("gen_ai.transfer.mode") == "pass_control":
                return False
            tr.by_id[sp["id"]] = sp
            if sp["parent"] in tr.by_id:
                tr.children[sp["parent"]].append(sp)
            elif sp["parent"]:
                orphans.add(sp["parent"])
            if not model and op != "execute_tool":
                continue
            key = otel.run_key(tr, sp, True)
            run = st["runs"].get(key)
            if run is None or (run.calls and run.calls[0] is run.agent):
                return False
            if model:
                if not otel._usage(sp):
                    continue
                if run.agent is None and (not run.calls or sp["start"] < run.starts[0]):
                    return False
                changed.setdefault(key, set()).update(id(c) for c in run.add_call(sp))
            else:
                c = run.add_tool(sp)
                if c is not None:
                    changed.setdefault(key, set()).add(id(c))
        for key, ids in changed.items():  # only the calls whose tools changed are labelled again
            run = st["runs"][key]
            for c in run.calls:
                if id(c) in ids:
                    st["recs"][key][id(c)] = self._record(run, c)
        return True

    def tick(self, now_ms=None):
        """Read what the trace files gained and return the frame data (see build_frame)."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        since_ms = now_ms - self.window_ms
        self.discover(now_ms)
        for f, r in list(self.readers.items()):
            try:
                items, reset = r.read()
            except OSError:  # deleted: its spans stay until their traces leave the window
                del self.readers[f]
                continue
            if reset:
                self._drop_file(f)
            for item in items:
                self._add(f, item)
            if _mtime(f) < since_ms:
                del self.readers[f]  # its spans stay until their traces leave the window
        for tid in self.dirty:
            if self.spans.get(tid):
                self.calls[tid] = self._calls(tid)
            else:
                self.calls.pop(tid, None)  # a trace record whose spans have not come yet
                self.state.pop(tid, None)
                self.new.pop(tid, None)
        self.dirty = set()
        since_ns = since_ms * 1_000_000
        for tid in [t for t in self.spans if self.latest.get(t, 0) < since_ns]:
            del self.spans[tid]  # no span of it starts or ends in the window: no call of it can be in it
            self.calls.pop(tid, None)
            self.workflows.pop(tid, None)
            self.latest.pop(tid, None)
            self.state.pop(tid, None)
            self.new.pop(tid, None)
        recs, runs = {}, collections.defaultdict(set)
        for tid, calls in self.calls.items():
            for rec in calls:
                if since_ms <= rec["ts"] < now_ms:
                    if rec["open"]:
                        runs[rec["room"]].add((tid, rec["open"]))
                    last = trace_tool(rec["tools"][-1]) if rec["tools"] else "(text)"
                    recs.setdefault((rec["agent"], rec["room"]), []).append(
                        dict(rec, last=last, settled=True, open_tool=bool(rec["open"]), side=0.0))
        for room, open_runs in runs.items():  # one shared row per room, with the number of runs
            if len(open_runs) > 1:
                recs[(f"{otel.OPEN_RUN} ({len(open_runs)} runs)", room)] = recs.pop((otel.OPEN_RUN, room))
        return build_frame(recs, now_ms, self.window_ms)


def _mtime(path):
    try:
        return os.path.getmtime(path) * 1000
    except OSError:
        return 0


def build_frame(recs, now_ms, window_ms, side=None):
    """Frame data from {(agent, room): [records]}: header totals, rows, stalls in progress. `side`:
    {"cost": tool side costs in the window, "unverified": sessions without a matching cost record},
    for the transcript sources only."""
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
    o["side"] = (side or {}).get("cost", 0.0)
    o["side_unverified"] = (side or {}).get("unverified", 0)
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
    if o.get("side", 0) >= 0.005:  # outside the percentages, as in report
        total += f" + {_money(o['side'])} tool side costs"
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
