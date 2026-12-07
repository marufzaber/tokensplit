# SPDX-License-Identifier: Apache-2.0
"""OpenAI Agents SDK adapter: read the SDK's own trace export and reuse the OpenTelemetry rules.

Input: JSON lines of `Trace.export()` and `Span.export()` dicts from openai-agents-python
(src/agents/tracing), e.g. written by examples/openai_agents_jsonl.py:

    {"object": "trace", "id": "trace_…", "workflow_name": "Support", ...}
    {"object": "trace.span", "id": "span_…", "trace_id": "trace_…", "parent_id": …,
     "started_at": "2026-12-01T10:00:00.123+00:00", "ended_at": …, "span_data": {"type": …, …}}

Each span becomes a span in tokensplit.otel's shape, so every rule there applies unchanged:
  agent       -> invoke_agent (gen_ai.agent.name = name)
  generation  -> chat (model, usage)        response -> chat (usage; the SDK does not export a model)
  function    -> execute_tool               handoff  -> execute_tool with a pass_control transfer
                                                        from from_agent to to_agent
  trace workflow_name -> the room
Usage: input_tokens includes cached tokens; input_tokens_details.cached_tokens is the cache read
and cache_write_tokens the cache write. Prompts, outputs, tool arguments and results are never read.
"""
import collections, json, re
from datetime import datetime

from .otel import _files, line_filter

SOURCE = "openai_agents"


def _ns(ts):
    if not ts:
        return 0
    try:
        return int(datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp() * 1e9)
    except ValueError:
        return 0


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _usage_attrs(usage):
    if not isinstance(usage, dict):
        return {}
    inp = usage.get("input_tokens", usage.get("prompt_tokens"))
    out = usage.get("output_tokens", usage.get("completion_tokens"))
    if inp is None and out is None:
        return {}
    details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or usage.get("details") or {}
    details = details if isinstance(details, dict) else {}
    return {"gen_ai.usage.input_tokens": _int(inp), "gen_ai.usage.output_tokens": _int(out),
            "gen_ai.usage.cache_read.input_tokens": _int(details.get("cached_tokens")),
            "gen_ai.usage.cache_write.input_tokens": _int(details.get("cache_write_tokens"))}


def _attrs(data):
    """(span name, gen_ai attributes) for one span_data dict; only names, models and counts are kept."""
    kind = data.get("type")
    if kind == "agent":
        name = str(data.get("name") or "agent")
        return f"invoke_agent {name}", {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": name}
    if kind in ("generation", "response"):
        a = {"gen_ai.operation.name": "chat", **_usage_attrs(data.get("usage"))}
        if kind == "generation" and data.get("model"):
            a["gen_ai.request.model"] = str(data["model"])
        return f"chat {a.get('gen_ai.request.model', '')}".strip(), a
    if kind == "function":
        name = str(data.get("name") or "function")
        return f"execute_tool {name}", {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name}
    if kind == "handoff":
        to = data.get("to_agent")
        a = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": f"handoff to {to}",
             "gen_ai.transfer.mode": "pass_control"}
        if to:
            a["gen_ai.transfer.target.name"] = str(to)
        return a["gen_ai.tool.name"], a
    return str(kind or "span"), {}


_IDS = re.compile(r'"(?:trace_)?id"\s*:\s*"([^"]*)"')  # a trace record's id, a span's trace_id (and its id)


def _lines(path, quality, wanted=None):
    with open(path) as fh:
        text = fh.read()
    try:
        doc = json.loads(text)
        items = doc if isinstance(doc, list) else (doc.get("data") or doc.get("items") or [doc])
        yield from items
        return
    except ValueError:
        pass
    del text  # JSON lines: read one at a time
    with open(path) as fh:
        for line in fh:
            if line.strip() and (wanted is None or wanted(line)):
                try:
                    yield json.loads(line)
                except ValueError:
                    quality["otel_lines_unreadable"] += 1


def load_spans(paths, quality=None, keep=None, seen=None):
    """Spans in tokensplit.otel's shape from OpenAI Agents SDK export files.

    keep and seen as in tokensplit.otel.load_spans. A trace's own record (its workflow name) counts
    as part of the trace, like its spans."""
    quality = quality if quality is not None else collections.Counter()
    workflows, raw = {}, []
    wanted = line_filter(keep, _IDS)
    for path in _files(paths):
        for item in _lines(path, quality, wanted):
            if not isinstance(item, dict):
                quality["otel_spans_unreadable"] += 1
                continue
            obj = item.get("object")
            tid = item.get("id") if obj == "trace" else item.get("trace_id", "")
            if obj in ("trace", "trace.span"):
                if seen is not None:
                    seen.add(tid)
                if keep is not None and not keep(tid):
                    continue
            if obj == "trace":
                workflows[tid] = item.get("workflow_name")
            elif obj == "trace.span" and isinstance(item.get("span_data"), dict):
                raw.append(item)
            else:
                quality["otel_spans_unreadable"] += 1
    spans = []
    for item in raw:
        data = item["span_data"]
        name, attrs = _attrs(data)
        spans.append({"trace": item.get("trace_id", ""), "id": item.get("id", ""),
                      "parent": item.get("parent_id") or None, "name": name,
                      "start": _ns(item.get("started_at")), "end": _ns(item.get("ended_at")),
                      "attrs": attrs, "service": workflows.get(item.get("trace_id")),
                      "_from": data.get("from_agent") if data.get("type") == "handoff" else None})
    _attach_handoffs(spans)
    for s in spans:
        s.pop("_from", None)
    return spans


def _attach_handoffs(spans):
    """A handoff span that is not inside its source agent's span is attached to that agent's latest
    run in the trace, so the hand-off counts against the agent that made it."""
    by_id = {s["id"]: s for s in spans}
    agents = collections.defaultdict(list)
    for s in spans:
        if s["attrs"].get("gen_ai.operation.name") == "invoke_agent":
            agents[(s["trace"], s["attrs"]["gen_ai.agent.name"])].append(s)
    for s in spans:
        src = s["_from"]
        if not src:
            continue
        p = by_id.get(s["parent"])
        if p is not None and p["attrs"].get("gen_ai.agent.name") == src:
            continue
        runs = [a for a in agents.get((s["trace"], str(src)), []) if a["start"] <= s["start"]]
        if runs:
            s["parent"] = max(runs, key=lambda a: a["start"])["id"]

