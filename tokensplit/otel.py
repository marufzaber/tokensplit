# SPDX-License-Identifier: Apache-2.0
"""OpenTelemetry adapter: build a tokensplit report from OTLP/JSON traces (GenAI semantic conventions).

Input: OTLP/JSON trace files, as written by the OpenTelemetry Collector file exporter or an OTLP
JSON exporter. A file holds one {"resourceSpans": [...]} document, or one document per line
(.jsonl). A directory is read recursively for *.json and *.jsonl. Standard library only.

Rules (GenAI semantic conventions, github.com/open-telemetry/semantic-conventions-genai):
- A **model call** is a span whose gen_ai.operation.name is an inference operation (chat,
  generate_content, text_completion, realtime_inference). Tokens come only from these spans,
  because agent spans may repeat the same usage. If an invoke_agent span reports usage and none
  of its own model calls do, the agent span counts as one model call.
  gen_ai.usage.input_tokens includes cached tokens; cache_read / cache_write are subsets of it.
- The **agent** of a call is the nearest invoke_agent ancestor (gen_ai.agent.name, else
  gen_ai.agent.id). Its **room** is the nearest invoke_workflow / invoke_{entrypoint} ancestor,
  else the resource's service.name.
- Each execute_tool span belongs to the latest model call of the same agent invocation that
  started before it. A tool is **coordination** when the framework marks a hand-off: it has
  gen_ai.transfer.mode or gen_ai.transfer.target.name, or it invokes another agent (agent as a
  tool). Other tools are **work**. A call is labeled like a Claude Code call: work, coordination,
  or mixed (half each). A call with no tools is work, except inside a plan span: planning and task
  decomposition count as coordination.
- **Who causes whom**: an invoke_agent span started by another agent, through an agent-as-tool
  span or a pass_control transfer that names it, puts its calls' spend on the pair "A -> B".
- Not measured from traces: base overhead, coordination carry, waste, stall (all 0).
"""
import bisect, collections, glob, json, os, re
from datetime import datetime, timezone

from . import parallel
from .attribute import BUCKETS, safe_model
from .pairs import cap_pairs
from .pricing import basis, cost

INFERENCE = {"chat", "generate_content", "text_completion", "realtime_inference"}
NO_AGENT = "Unmapped (no invoke_agent span)"


class OtelError(ValueError):
    pass


def _value(v):
    """An OTLP/JSON AnyValue as a Python value."""
    if not isinstance(v, dict):
        return v
    if "stringValue" in v:
        return v["stringValue"]
    if "intValue" in v:
        try:
            return int(v["intValue"])  # OTLP/JSON encodes 64-bit ints as strings
        except (TypeError, ValueError):
            return None
    if "doubleValue" in v:
        return v["doubleValue"]
    if "boolValue" in v:
        return v["boolValue"]
    if "arrayValue" in v:
        return [_value(x) for x in (v["arrayValue"] or {}).get("values", [])]
    return None


# The span attributes the rules and `doctor` read: the one allowlist. Others (message content, tool
# arguments and results) are dropped while reading, so memory does not grow with what the agents said,
# and `tokensplit record` never writes them (tests/test_record.py checks this list against the code).
KEEP_ATTRS = frozenset((
    "gen_ai.operation.name", "gen_ai.agent.name", "gen_ai.agent.id", "gen_ai.request.model",
    "gen_ai.response.model", "gen_ai.tool.name", "gen_ai.transfer.mode", "gen_ai.transfer.target.name",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_write.input_tokens", "gen_ai.usage.prompt_tokens", "gen_ai.usage.completion_tokens",
    "service.name",
    "openinference.span.kind"))  # doctor: spans that use OpenInference instead of gen_ai.*
KEEP_PREFIXES = ("llm.token_count",)  # doctor, as above


def keep_attr(key):
    return key in KEEP_ATTRS or (isinstance(key, str) and key.startswith(KEEP_PREFIXES))


def _attrs(lst):
    return {a["key"]: _value(a.get("value")) for a in (lst or [])
            if isinstance(a, dict) and keep_attr(a.get("key"))}


def _files(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            out += sorted(glob.glob(os.path.join(p, "**", "*.json"), recursive=True))
            out += sorted(glob.glob(os.path.join(p, "**", "*.jsonl"), recursive=True))
        elif os.path.isfile(p):
            out.append(p)
        else:
            raise OtelError(f"{p}: no such file or directory")
    return out


def line_filter(keep, pattern):
    """For JSON-lines input read with keep(trace_id): a test that is False for a line that surely holds
    no kept trace, so the line need not be parsed. `pattern` finds the trace ids in a raw line. A line
    is parsed when no id is found or one has an escape, and always when spans without an id are kept."""
    if keep is None or keep("") or keep(None):
        return None

    def wanted(line):
        ids = pattern.findall(line)
        return not ids or any(keep(t) or "\\" in t for t in ids)
    return wanted


_TRACE_ID = re.compile(r'"traceId"\s*:\s*"([^"]*)"')


def _documents(path, quality, wanted=None):
    with open(path) as fh:
        text = fh.read()
    try:
        yield json.loads(text)
        return
    except ValueError:
        pass
    del text  # JSON lines: one export request per line, read one at a time
    with open(path) as fh:
        for line in fh:
            if not line.strip() or (wanted is not None and not wanted(line)):
                continue
            try:
                yield json.loads(line)
            except ValueError:
                quality["otel_lines_unreadable"] += 1


def load_spans(paths, quality=None, keep=None, seen=None):
    """[span] from OTLP/JSON files: dict(trace, id, parent, name, start, end, attrs, service).

    keep(trace_id) -> bool, when given, keeps only those traces' spans; seen, when given, is a set
    that gets every trace id met (kept or not)."""
    quality = quality if quality is not None else collections.Counter()
    spans = []
    wanted = line_filter(keep, _TRACE_ID)
    for path in _files(paths):
        for doc in _documents(path, quality, wanted):
            spans += doc_spans(doc, quality, keep, seen)
    return spans


def doc_spans(doc, quality, keep=None, seen=None):
    """[span] from one OTLP/JSON export document (load_spans' shape; keep and seen as there)."""
    spans = []
    for rs in (doc.get("resourceSpans") or []) if isinstance(doc, dict) else []:
        service = _attrs((rs.get("resource") or {}).get("attributes")).get("service.name")
        for ss in rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans") or []:
            for s in ss.get("spans") or []:
                tid = s.get("traceId", "") if isinstance(s, dict) else ""
                if seen is not None:
                    seen.add(tid)
                if keep is not None and not keep(tid):
                    continue
                try:
                    spans.append({
                        "trace": tid, "id": s.get("spanId", ""),
                        "parent": s.get("parentSpanId") or None, "name": s.get("name", ""),
                        "start": int(s.get("startTimeUnixNano") or 0),
                        "end": int(s.get("endTimeUnixNano") or 0),
                        "attrs": _attrs(s.get("attributes")), "service": service})
                except (TypeError, ValueError):
                    quality["otel_spans_unreadable"] += 1
    return spans


def _op(s):
    return s["attrs"].get("gen_ai.operation.name") or ""


def _agent_name(s):
    a = s["attrs"]
    name = a.get("gen_ai.agent.name") or a.get("gen_ai.agent.id")
    if not name and s["name"].startswith("invoke_agent "):
        name = s["name"][len("invoke_agent "):]
    return str(name or "agent")


def _usage(s):
    """Anthropic-shaped usage dict from gen_ai.usage.*, or None when the span reports no tokens."""
    a = s["attrs"]
    inp, out = a.get("gen_ai.usage.input_tokens"), a.get("gen_ai.usage.output_tokens")
    if inp is None and out is None:  # older semantic-convention names, still emitted by some instrumentations
        inp, out = a.get("gen_ai.usage.prompt_tokens"), a.get("gen_ai.usage.completion_tokens")
    if inp is None and out is None:
        return None
    inp, out = int(inp or 0), int(out or 0)
    read = int(a.get("gen_ai.usage.cache_read.input_tokens") or 0)
    write = int(a.get("gen_ai.usage.cache_write.input_tokens") or 0)
    return {"input_tokens": max(0, inp - read - write), "cache_read_input_tokens": read,
            "cache_creation_input_tokens": write, "output_tokens": out}


def _model(s):
    a = s["attrs"]
    return a.get("gen_ai.response.model") or a.get("gen_ai.request.model")


class _Trace:
    def __init__(self, spans):
        self.by_id = {s["id"]: s for s in spans}
        self.children = collections.defaultdict(list)
        for s in spans:
            if s["parent"] in self.by_id:
                self.children[s["parent"]].append(s)

    def ancestors(self, s):
        seen = set()
        p = self.by_id.get(s["parent"])
        while p is not None and p["id"] not in seen:
            seen.add(p["id"])
            yield p
            p = self.by_id.get(p["parent"])

    def agent_of(self, s):
        """Nearest invoke_agent ancestor (or s itself), or None."""
        if _op(s) == "invoke_agent":
            return s
        return next((a for a in self.ancestors(s) if _op(a) == "invoke_agent"), None)

    def open_run(self, s):
        """The id of the span s's ancestry stops at because it is not loaded yet (an agent run still in
        progress: SDKs export a span when it ends, so parents come last), or None."""
        top = s
        for top in self.ancestors(s):
            pass
        return top["parent"] if top["parent"] and top["parent"] not in self.by_id else None

    def room_of(self, s):
        for a in self.ancestors(s):
            op = _op(a)
            if op.startswith("invoke_") and op != "invoke_agent":
                rest = a["name"][len(op):].strip()
                return rest or op
        return s["service"] or "?"

    def under_plan(self, s, agent):
        for a in self.ancestors(s):
            if agent is not None and a is agent:
                return False
            if _op(a) == "plan":
                return True
        return False

    def invokes_agent(self, tool):
        """True when an invoke_agent span runs inside this tool span (agent as a tool)."""
        stack = list(self.children.get(tool["id"], []))
        while stack:
            c = stack.pop()
            if _op(c) == "invoke_agent":
                return True
            stack += self.children.get(c["id"], [])
        return False


def _tool_name(tool):
    return str(tool["attrs"].get("gen_ai.tool.name") or tool["name"][len("execute_tool "):] or "")


def _tool_label(trace, tool, ov, matched):
    name = _tool_name(tool)
    if ov is not None:
        rule = ov.tool_rule(name)
        if rule:
            matched.append("tools:" + rule[0])
            return rule[1]
    a = tool["attrs"]
    if a.get("gen_ai.transfer.mode") or a.get("gen_ai.transfer.target.name") or trace.invokes_agent(tool):
        return "coordination"
    return "work"


def _call_label(labels, planning):
    labs = set(labels)
    if "mixed" in labs or ("work" in labs and "coordination" in labs):
        return "mixed"
    for lab in ("work", "coordination", "monitoring"):
        if lab in labs:
            return lab
    return "coordination" if planning else "work"


def _sender(trace, agent_span, spans_in_trace):
    """Name of the agent whose hand-off started this agent invocation, or None."""
    parent = trace.by_id.get(agent_span["parent"])
    me = _agent_name(agent_span)
    if parent is not None and _op(parent) == "execute_tool":
        src = trace.agent_of(parent)
        if src is not None and _agent_name(src) != me:
            return _agent_name(src)
    # pass_control: a transfer tool elsewhere in the trace names this agent and ended before it began
    best = None
    for t in spans_in_trace:
        a = t["attrs"]
        if (_op(t) == "execute_tool" and a.get("gen_ai.transfer.mode") == "pass_control"
                and a.get("gen_ai.transfer.target.name") == me and t["end"] <= agent_span["start"]):
            if best is None or t["end"] > best["end"]:
                best = t
    if best is not None:
        src = trace.agent_of(best)
        if src is not None and _agent_name(src) != me:
            return _agent_name(src)
    return None


def _split(label, usage, model, at_ms=None):
    """(tokens, cost, priced) per bucket for one call; `at_ms` picks dated price changes."""
    tot = sum(usage.values())
    c = cost(model, usage, at_ms=at_ms)
    priced = c is not None
    c = c or 0.0
    tokens, money = dict.fromkeys(BUCKETS, 0.0), dict.fromkeys(BUCKETS, 0.0)
    if label == "mixed":
        for b in ("work", "coordination"):
            tokens[b], money[b] = tot / 2, c / 2
    else:
        tokens[label], money[label] = tot, c
    return tokens, money, priced


OPEN_RUN = "agent run in progress"


def run_key(tr, s, open_runs=False):
    """The agent run a model call or tool span belongs to: its invoke_agent span's id, ("open", id of the
    missing ancestor) for a run still in progress (open_runs), else None (no agent span)."""
    agent = tr.agent_of(s)
    if agent:
        return agent["id"]
    if open_runs:
        run = tr.open_run(s)
        if run:
            return ("open", run)
    return None


class Run:
    """The model calls and tools of one agent run of a trace (or the calls outside any agent span), and
    the records of its calls. Calls are kept by start time; a tool belongs to the latest call that started
    at or before it. `tokensplit watch` adds the calls and tools of a growing run one at a time."""

    def __init__(self, tr, tid, key, ov):
        self.tr, self.tid, self.key, self.ov = tr, tid, key, ov
        self.agent = tr.by_id.get(key) if not isinstance(key, tuple) else None
        self.calls, self.starts, self.spans_in = [], [], []  # calls by start; every call span given (with or without usage)
        self.tools = []      # tool spans, in the order given
        self.own = {}        # call span id -> [(label, rules, start, name)] of its tools

    def add_call(self, c):
        """Add a model call span with usage; returns the calls whose tools changed (it, and the call
        before it when it takes over some of that call's tools)."""
        i = bisect.bisect_right(self.starts, c["start"])
        self.calls.insert(i, c)
        self.starts.insert(i, c["start"])
        self.own[c["id"]] = []
        changed = [c]
        if i > 0:
            prev = self.calls[i - 1]
            moved = [x for x in self.own[prev["id"]] if x[2] >= c["start"]]
            if moved:
                self.own[prev["id"]] = [x for x in self.own[prev["id"]] if x[2] < c["start"]]
                self.own[c["id"]] = moved
                changed.append(prev)
        return changed

    def add_tool(self, t):
        """Add a tool span; returns the call it belongs to, or None (no call started before it)."""
        self.tools.append(t)
        i = bisect.bisect_right(self.starts, t["start"]) - 1
        if i < 0:
            return None
        rules = []
        self.own[self.calls[i]["id"]].append((_tool_label(self.tr, t, self.ov, rules), rules, t["start"], _tool_name(t)))
        return self.calls[i]

    def finish(self, tspans):
        """Name, room and who started it; call once the run's calls and tools are in."""
        agent = self.agent
        self.name = _agent_name(agent) if agent else (OPEN_RUN if isinstance(self.key, tuple) else NO_AGENT)
        self.room = self.tr.room_of(agent if agent else self.calls[0]) if self.calls else "?"
        self.sender = _sender(self.tr, agent, tspans) if agent else None

    def record(self, c):
        """The record of call c (one of self.calls)."""
        if c is self.agent:  # agent-level usage only: label by all of its tools
            mine = [x for xs in self.own.values() for x in xs]
        else:
            mine = self.own[c["id"]]
        label = _call_label([x[0] for x in mine], self.tr.under_plan(c, self.agent))
        tok, money, priced = _split(label, _usage(c), _model(c), c["start"] // 1_000_000)
        return {"ts": c["start"] // 1_000_000, "model": _model(c), "label": label, "agent": self.name,
                "room": self.room, "sender": self.sender, "trace": self.tid, "tokens": tok, "cost": money,
                "priced": priced, "agent_level": c is self.agent, "rules": [r for x in mine for r in x[1]],
                "tools": [x[3] for x in sorted(mine, key=lambda x: x[2])],
                "open": self.key[1] if isinstance(self.key, tuple) else None}


def trace_runs(tr, tid, tspans, ov=None, open_runs=False):
    """{run key: Run} for one trace's spans, in the order the runs first appear."""
    groups = collections.defaultdict(lambda: {"calls": [], "tools": []})
    for s in tspans:
        op = _op(s)
        if op in INFERENCE or op == "execute_tool":
            groups[run_key(tr, s, open_runs)]["calls" if op in INFERENCE else "tools"].append(s)
    # agent spans that report usage while none of their own model calls do
    for s in tspans:
        if _op(s) == "invoke_agent" and _usage(s) and not any(_usage(c) for c in groups[s["id"]]["calls"]):
            groups[s["id"]]["calls"] = [s]
    runs = {}
    for key, g in groups.items():
        run = runs[key] = Run(tr, tid, key, ov)
        run.spans_in = g["calls"]
        for c in sorted((c for c in g["calls"] if _usage(c)), key=lambda c: c["start"]):
            run.calls.append(c)
            run.starts.append(c["start"])
            run.own[c["id"]] = []
        for t in g["tools"]:
            run.add_tool(t)
        run.finish(tspans)
    return runs


def calls_from_spans(spans, ov=None, open_runs=False):
    """Yield one record per model call: ts (ms), model, label, agent, room, sender, tokens, cost, priced,
    tools (the names of its tools, in order).

    open_runs (tokensplit watch): a call outside any agent span whose ancestry stops at a span not
    loaded yet belongs to an agent run still in progress: agent OPEN_RUN, and "open" names the run."""
    by_trace = collections.defaultdict(list)
    for s in spans:
        by_trace[s["trace"]].append(s)
    for tid, tspans in by_trace.items():
        for run in trace_runs(_Trace(tspans), tid, tspans, ov, open_runs).values():
            for c in run.calls:
                yield run.record(c)


# report["source"] -> how the report names its input
SOURCES = {"otel": "OpenTelemetry traces", "openai_agents": "OpenAI Agents SDK traces"}


def _file_sums(path):
    """Sums for one trace file (run in a worker process when there are many files), without the
    traces in state()["exclude"]. "trace_ids" is every trace the file holds a part of."""
    st = parallel.state()
    quality, seen, ex = collections.Counter(), set(), st.get("exclude")
    spans = st["loader"]([path], quality, keep=(lambda t: t not in ex) if ex else None, seen=seen)
    part = _sums(spans, quality)
    part["trace_ids"] = seen
    return part


def _joint_sums(paths):
    """Sums for the traces in state()["only"], read from all of `paths` together."""
    only = parallel.state()["only"]
    spans = parallel.state()["loader"](paths, collections.Counter(), keep=only.__contains__)
    return _sums(spans, collections.Counter())  # unreadable lines: already counted per file


def apply_agent_rule(rec, ov):
    """Move a call record into its agent's override bucket, if it has one; returns the rule or None."""
    rule = ov.agent_bucket(rec["agent"]) if ov is not None else None
    if rule:
        tot_t, tot_c = sum(rec["tokens"].values()), sum(rec["cost"].values())
        rec["tokens"], rec["cost"] = dict.fromkeys(BUCKETS, 0.0), dict.fromkeys(BUCKETS, 0.0)
        rec["tokens"][rule[1]], rec["cost"][rule[1]] = tot_t, tot_c
    return rule


def _sums(spans, quality):
    st = parallel.state()
    ov, since_ms, until_ms = st["overrides"], st["since_ms"], st["until_ms"]
    agg = collections.defaultdict(lambda: {"tokens": dict.fromkeys(BUCKETS, 0.0),
                                           "cost": dict.fromkeys(BUCKETS, 0.0), "calls": 0})
    pairs = collections.defaultdict(lambda: {"cost": 0.0, "tokens": 0.0})
    unpriced_models = collections.Counter()
    traces, traces_no_agent = set(), set()
    first = last = None
    for rec in calls_from_spans(spans, ov):
        if (since_ms is not None and rec["ts"] < since_ms) or (until_ms is not None and rec["ts"] >= until_ms):
            continue
        if ov is not None:
            ov.hits.update(rec["rules"])  # only calls inside the window
            rule = apply_agent_rule(rec, ov)
            if rule:
                ov.hits["agents:" + rule[0]] += 1
        first = rec["ts"] if first is None else min(first, rec["ts"])
        last = rec["ts"] if last is None else max(last, rec["ts"])
        traces.add(rec["trace"])
        if rec["agent"] == NO_AGENT:
            traces_no_agent.add(rec["trace"])
        quality["calls"] += 1
        if rec["agent_level"]:
            quality["calls_agent_level"] += 1
        if not rec["priced"] and sum(rec["tokens"].values()) > 0:
            quality["calls_unpriced"] += 1
            unpriced_models[safe_model(rec["model"])] += 1
        for key in ("office", "room:" + rec["room"], "agent:" + rec["agent"] + " | " + rec["room"]):
            g = agg[key]
            g["calls"] += 1
            for b in BUCKETS:
                g["tokens"][b] += rec["tokens"][b]
                g["cost"][b] += rec["cost"][b]
        if rec["sender"]:
            pk = rec["sender"] + " -> " + rec["agent"]
            pairs[pk]["cost"] += sum(rec["cost"].values())
            pairs[pk]["tokens"] += sum(rec["tokens"].values())
    hits = dict(ov.hits) if ov is not None else {}
    if ov is not None:
        ov.hits.clear()
    return {"agg": dict(agg), "pairs": dict(pairs), "unpriced": dict(unpriced_models), "quality": dict(quality),
            "traces": traces, "no_agent": traces_no_agent, "first": first, "last": last, "hits": hits}


def build_report_otel(paths, days=None, now=None, since=None, until=None, label=None, overrides=None,
                      loader=None, source="otel", jobs=None):
    """The report dict (report.json shape) for trace files. No office API, no ~/.isomux.

    `loader(paths, quality, keep, seen)` returns spans in load_spans' shape (default: OTLP/JSON); other trace
    formats map onto it and share every rule below. With no days/since/until, every span counts.

    Files are read one at a time (in `jobs` worker processes when there are many), so memory is
    bounded by the largest file. Traces whose spans are spread over several files are then read
    again, together (memory: those traces only), and the files that hold them are summed without
    them, so the result is the same as reading every file at once."""
    now = now or datetime.now(timezone.utc)
    end = until or now
    if since is not None:
        since_ms = int(since.timestamp() * 1000)
    elif days is not None:
        since_ms = int(end.timestamp() * 1000) - days * 86400000
    else:
        since_ms = None
    until_ms = int(until.timestamp() * 1000) if until else None

    agg = collections.defaultdict(lambda: {"tokens": dict.fromkeys(BUCKETS, 0.0),
                                           "cost": dict.fromkeys(BUCKETS, 0.0), "calls": 0})
    agg["office"]
    pairs = collections.defaultdict(lambda: {"cost": 0.0, "tokens": 0.0})
    unpriced_models = collections.Counter()
    quality = collections.Counter()
    traces, traces_no_agent, seen, split = set(), set(), set(), set()
    first = last = None
    files = _files(paths)
    extra = {"loader": loader or load_spans, "since_ms": since_ms, "until_ms": until_ms}
    parts = list(parallel.map_files(_file_sums, files, overrides, extra, jobs, min_items=parallel.MIN_TRACE_FILES))
    for p in parts:
        split |= p["trace_ids"] & seen
        seen |= p["trace_ids"]
    del seen
    if split:  # second pass: the files that hold part of a split trace, without those traces ...
        redo = [i for i, p in enumerate(parts) if p["trace_ids"] & split]
        again = parallel.map_files(_file_sums, [files[i] for i in redo], overrides, dict(extra, exclude=split),
                                   jobs, min_items=parallel.MIN_TRACE_FILES)
        for i, p in zip(redo, again):
            parts[i] = p
        # ... plus the split traces, read together
        parts += parallel.map_files(_joint_sums, [[files[i] for i in redo]], overrides,
                                    dict(extra, only=split), n_jobs=1)
    for p in parts:
        for k, g in p["agg"].items():
            mine = agg[k]
            mine["calls"] += g["calls"]
            for part in ("tokens", "cost"):
                for b in BUCKETS:
                    mine[part][b] += g[part][b]
        for k, v in p["pairs"].items():
            pairs[k]["cost"] += v["cost"]
            pairs[k]["tokens"] += v["tokens"]
        unpriced_models.update(p["unpriced"])
        quality.update(p["quality"])
        traces |= p["traces"]
        traces_no_agent |= p["no_agent"]
        if p["first"] is not None:
            first = p["first"] if first is None else min(first, p["first"])
            last = p["last"] if last is None else max(last, p["last"])
        if overrides is not None:
            overrides.hits.update(p["hits"])
    quality["sessions_total"] = len(traces)  # a trace plays the part of a session
    quality["sessions_unmapped"] = len(traces_no_agent)
    quality["sessions_housekeeping"] = 0
    quality = dict(quality)
    if unpriced_models:
        quality["unpriced_models"] = dict(unpriced_models)
    if since_ms is None and until_ms is None:
        span_days = ((last - first) / 86400000) if first is not None else 0
        days = max(1, int(span_days) + (span_days > int(span_days)))
        label = label or "All spans in the trace files"
    elif days is None:
        span = ((end - since).total_seconds() / 86400) if since else 0
        days = int(span) if span == int(span) else round(span, 1)
    res = {"generated": now.isoformat(), "days": days, "quality": quality, "groups": agg,
           "pairs": cap_pairs(pairs), "prices": basis(), "source": source}
    if overrides is not None:
        res["overrides"] = overrides.summary()
    if label or since or until:
        start_ms = since_ms if since_ms is not None else (first or 0)  # all spans: from the first call
        res["window"] = {"since": datetime.fromtimestamp(start_ms / 1000, timezone.utc).isoformat(),
                         "until": until.isoformat() if until else None, "label": label}
    return res
