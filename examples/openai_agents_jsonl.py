# SPDX-License-Identifier: Apache-2.0
"""Write OpenAI Agents SDK traces to a JSON lines file that `tokensplit report --openai-agents` reads.

Not part of the tokensplit package (it imports the SDK). Copy it into your project:

    from openai_agents_jsonl import JsonlTraceFile
    from agents import add_trace_processor
    add_trace_processor(JsonlTraceFile("agent-traces.jsonl"))

then, after some runs:

    tokensplit report --openai-agents agent-traces.jsonl --out report.html

or, while they run:

    tokensplit watch --openai-agents agent-traces.jsonl

Only what tokensplit needs is written: span ids, times, types, agent and tool names, models, token
usage and hand-off source/target. Prompts, model outputs, tool arguments and tool results are
dropped before anything reaches the file.
"""
import json
import threading

from agents.tracing import TracingProcessor

KEEP = {
    "agent": ("type", "name"),
    "generation": ("type", "model", "usage"),
    "response": ("type", "usage"),
    "function": ("type", "name"),
    "handoff": ("type", "from_agent", "to_agent"),
}


class JsonlTraceFile(TracingProcessor):
    def __init__(self, path):
        self._path = path
        self._lock = threading.Lock()

    def _write(self, item):
        with self._lock, open(self._path, "a") as fh:
            fh.write(json.dumps(item, default=str) + "\n")

    def on_trace_start(self, trace):
        data = trace.export()
        if data:
            self._write({"object": "trace", "id": data.get("id"), "workflow_name": data.get("workflow_name")})

    def on_trace_end(self, trace):
        pass

    def on_span_start(self, span):
        # Agent spans are also written when they start, so `tokensplit watch` can name a run in
        # progress; the record written at the end replaces this one.
        data = span.export()
        if data and (data.get("span_data") or {}).get("type") == "agent":
            self._write_span(data)

    def on_span_end(self, span):
        data = span.export()
        if data:
            self._write_span(data)

    def _write_span(self, data):
        sd = data.get("span_data") or {}
        keep = KEEP.get(sd.get("type"), ("type",))
        self._write({"object": "trace.span", "id": data.get("id"), "trace_id": data.get("trace_id"),
                     "parent_id": data.get("parent_id"), "started_at": data.get("started_at"),
                     "ended_at": data.get("ended_at"), "span_data": {k: sd.get(k) for k in keep}})

    def shutdown(self):
        pass

    def force_flush(self):
        pass
