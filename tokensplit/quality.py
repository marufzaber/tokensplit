# SPDX-License-Identifier: Apache-2.0
"""Data-quality box: how much of the report rests on complete data, and how to fix each gap.

``data_quality(report)`` reads the report.json dict written by `tokensplit report` and returns
  {"score_pct": int | None, "items": [...], "estimates": [...]}
Each item is {"key", "label", "value", "ok", "tip"}; ``tip`` is a one-line fix (empty when ok).

Score = share of spend in sessions matched to an agent (or to Isomux housekeeping)
        x share of model calls that have a price.
Both factors are what the report needs to attribute dollars to a known agent.

Inputs used:
  quality: {"sessions_total", "sessions_unmapped", "calls", "calls_unpriced",
            optional "sessions_housekeeping", optional "unpriced_models": {model: calls}}
  groups:  "office" and "agent:<name> | <room>" groups (cost per bucket)
"""
import html
import json
import sys

from .otel import SOURCES as TRACE_SOURCES
from .pricing import PRICES_HINT

UNMAPPED_PREFIX = "Unmapped"
HOUSEKEEPING_ROOM = "Isomux housekeeping"

ESTIMATES = [
    ("carry", "Coordination carry is estimated: coordination characters in the conversation times a "
              "tokens-per-character rate fitted per session, not measured per token."),
    ("base_overhead", "Base overhead is estimated from each session's first call: its input minus the "
                      "first prompt's length."),
    ("cost", "Dollars use list API prices from the price table and match Claude Code's own cost for the "
             "same calls. Web search fees and Claude Code's helper calls are not in the transcripts: they are "
             "added as a separate line, as of each session's latest cost record (for the calls it covers), and "
             "missing when that record does not match the calls before it."),
    ("split", "Token totals per call are exact; the split into buckets is rule-based."),
]

# For a report with no "side_costs" block (written before #10): nothing was added.
COST_WITHOUT_SIDE_COSTS = ("Dollars use list API prices from the price table and match Claude Code's own cost "
                           "for the same calls; web search fees and Claude Code's helper calls are not in the "
                           "transcripts and are left out.")

def _own_prices(text, report):
    """The cost estimate's wording when a --prices file was laid over the built-in table (#78 QA)."""
    p = report.get("prices") or {}
    if p.get("file") in (None, "built-in"):
        return text
    return text.replace("list API prices from the price table", f"list API prices from the price table and {p['file']}")


# For --otel reports (#1): what traces can and cannot tell.
OTEL_ESTIMATES = [
    ("not_measured", "Base overhead, coordination carry, waste and stall are not measured from traces "
                     "(shown as 0)."),
    ("cost", "Dollars use list API prices from the price table; they are not the provider's bill."),
    ("split", "Token totals come from inference spans; the split into buckets follows the hand-offs the "
              "trace marks (transfer attributes, agents called as tools, plan spans)."),
]


def _cost(g):
    return sum((g or {}).get("cost", {}).values())


def _pct(x, t):
    return 100.0 * x / t if t else 0.0


def data_quality(report):
    q = report.get("quality") or {}
    groups = report.get("groups") or {}
    office_cost = _cost(groups.get("office"))

    unmapped_cost = unknown_room_cost = 0.0
    for k, g in groups.items():
        if not k.startswith("agent:"):
            continue
        name, _, room = k[len("agent:"):].partition(" | ")
        if name.startswith(UNMAPPED_PREFIX):
            unmapped_cost += _cost(g)
        elif room.startswith("?"):
            unknown_room_cost += _cost(g)

    sessions = q.get("sessions_total", 0)
    unmapped_all = q.get("sessions_unmapped", 0)
    hk = q.get("sessions_housekeeping")  # housekeeping sessions are also counted as unmapped
    unmapped = max(0, unmapped_all - hk) if hk is not None else unmapped_all
    calls, unpriced = q.get("calls", 0), q.get("calls_unpriced", 0)
    models = q.get("unpriced_models") or {}

    if report.get("source") in TRACE_SOURCES:  # --otel, --openai-agents
        dq = _otel_quality(q, office_cost, unmapped_cost, unknown_room_cost, sessions, unmapped_all,
                           calls, unpriced, models)
        dq["estimates"] = [dict(e, text=_own_prices(e["text"], report)) for e in dq["estimates"]]
        return dq

    isomux = not report.get("source")  # --claude-code reports have no Isomux logs or housekeeping (#68)
    where = ("~/.isomux/provider-homes exists" if isomux else "the --codex folder (default ~/.codex)"
             if report.get("source") == "codex" else "the --opencode path (default ~/.local/share/opencode)"
             if report.get("source") == "opencode" else "the --claude-code folder (default ~/.claude)")
    items = [{"key": "sessions", "label": "Sessions read", "value": f"{sessions:,}", "ok": sessions > 0,
              "tip": "" if sessions else f"No transcripts in the window: check {where} and widen --days."}]

    unmapped_label = f"{unmapped:,}" + (f" ({_pct(unmapped_cost, office_cost):.1f}% of spend)" if office_cost else "")
    if hk is None and unmapped_all:
        unmapped_label += ", includes housekeeping"
    out_of_scope = q.get("sessions_out_of_scope")
    items.append({
        "key": "unmapped", "label": "Sessions not matched to an agent", "value": unmapped_label,
        **({"note": "With --scope mine these are skipped and counted under \"outside your scope\"."}
           if out_of_scope is not None else {}),
        "ok": unmapped_cost <= 0.005 * office_cost,
        "tip": "Usually scripts, schedules or agents whose Isomux logs were deleted; keep ~/.isomux/logs "
               "for the whole window." if isomux and unmapped_cost > 0.005 * office_cost else ""})

    if out_of_scope is not None:
        items.append({"key": "scope", "label": "Sessions outside your scope (skipped unread)",
                      "value": f"{out_of_scope:,}", "ok": True, "tip": "",
                      "note": "Other members' agents, plus sessions with no known agent; "
                              "office owners can use --scope all."})

    if isomux or hk:
        items.append({"key": "housekeeping", "label": "Isomux housekeeping sessions",
                      "value": f"{hk:,}" if hk is not None else "not counted",
                      "ok": True, "tip": "", "note": "Chat summaries Isomux runs itself; counted as monitoring."})

    if unknown_room_cost:
        items.append({
            "key": "unknown_room", "label": "Spend by agents with no known room",
            "value": f"{_pct(unknown_room_cost, office_cost):.1f}% of spend",
            "ok": unknown_room_cost <= 0.005 * office_cost,
            "tip": "Run with ISOMUX_AGENT_TOKEN set so agent names and rooms load; removed agents "
                   "may still lack a room."})

    items += _codex_items(q)
    items += _opencode_items(q)
    items.append(_unpriced_item(calls, unpriced, models, "These count as $0. Add their prices: " + PRICES_HINT + "."))
    if report.get("source") == "codex":
        return {"score_pct": _score(calls, office_cost, unmapped_cost, unpriced), "items": items,
                "estimates": [{"key": k, "text": _own_prices(t, report)} for k, t in CODEX_ESTIMATES]}
    if report.get("source") == "opencode":
        return {"score_pct": _score(calls, office_cost, unmapped_cost, unpriced), "items": items,
                "estimates": [{"key": k, "text": _own_prices(t, report)} for k, t in OPENCODE_ESTIMATES]}
    side = "side_costs" in report
    return {"score_pct": _score(calls, office_cost, unmapped_cost, unpriced), "items": items,
            "estimates": [{"key": k, "text": _own_prices(t if k != "cost" or side else COST_WITHOUT_SIDE_COSTS, report)}
                          for k, t in ESTIMATES]}


# --codex (#114, experimental)
CODEX_ESTIMATES = [e for e in ESTIMATES if e[0] != "cost"] + [
    ("cost", "Dollars use list API prices from the price table; Codex records no bill to compare them with, and "
             "web search fees are not included."),
    ("experimental", "Codex support is experimental: built from Codex's source, not yet checked against real logs."),
]


def _codex_items(q):
    """Data-quality lines for Codex rollouts (#114), in Codex and Isomux reports alike."""
    items = []
    if q.get("codex_web_search_calls"):
        items.append({"key": "codex_web_search", "label": "Codex web searches (not priced)",
                      "value": f"{q['codex_web_search_calls']:,}", "ok": True, "tip": "",
                      "note": "OpenAI's web search fee is per model and not priced here; the searches are counted."})
    if q.get("codex_files_compressed_unread"):
        items.append({"key": "codex_compressed", "label": "Compressed Codex rollouts not read",
                      "value": f"{q['codex_files_compressed_unread']:,}", "ok": False,
                      "tip": "Python 3.14+ reads .jsonl.zst rollouts, or install the zstandard package."})
    if q.get("codex_sessions_unverified"):
        items.append({"key": "codex_unverified", "label": "Codex threads not counted (inherited usage unclear)",
                      "value": f"{q['codex_sessions_unverified']:,}", "ok": False,
                      "tip": "Older forked or sub-agent threads, whose own usage cannot be told from the copied "
                             "parent's; a newer Codex writes per-call usage records."})
    return items


# --opencode (#118, experimental)
OPENCODE_ESTIMATES = [e for e in ESTIMATES if e[0] != "cost"] + [
    ("cost", "Dollars use list API prices from the price table, not the cost OpenCode records per call (which "
             "follows your provider and plan)."),
    ("experimental", "OpenCode support is experimental: built from OpenCode's source and checked against a few real "
                     "sessions without tools; tools and sub-agents are not yet checked against real logs."),
]


def _opencode_items(q):
    """Data-quality lines for OpenCode databases (#118), in OpenCode and Isomux reports alike."""
    items = []
    unread = q.get("opencode_dbs_unread", 0) + q.get("opencode_sessions_unread", 0)
    if unread:
        items.append({"key": "opencode_unread", "label": "OpenCode databases or sessions not read",
                      "value": f"{unread:,}", "ok": False,
                      "tip": "The database could not be opened, even from a copy: check its permissions, and that "
                             "this Python's SQLite has JSON and window functions (3.25 or newer)."})
    if q.get("opencode_dbs_unsettled"):
        items.append({"key": "opencode_unsettled", "label": "OpenCode databases not read (busy while copied)",
                      "value": f"{q['opencode_dbs_unsettled']:,}", "ok": False,
                      "tip": "OpenCode wrote to the database during every copy, so no consistent copy could be "
                             "made. Run the report again when it is less busy."})
    if q.get("opencode_copied_calls_skipped"):
        items.append({"key": "opencode_forks", "label": "OpenCode calls copied into forks (not counted again)",
                      "value": f"{q['opencode_copied_calls_skipped']:,}", "ok": True, "tip": "",
                      "note": "A forked session copies its parent's history; those calls count once, in the parent."})
    return items


def _unpriced_item(calls, unpriced, models, tip):
    value = f"{unpriced:,} of {calls:,} ({_pct(unpriced, calls):.1f}%)"
    if models:
        top = sorted(models.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        value += ": " + ", ".join(m for m, _ in top)
    return {"key": "unpriced", "label": "Calls with no price", "value": value, "ok": unpriced == 0,
            "tip": tip if unpriced else ""}


def _score(calls, office_cost, unmapped_cost, unpriced):
    if calls <= 0:
        return None
    # With no priced spend at all, the priced factor (0) decides the score.
    matched = max(0.0, 1 - unmapped_cost / office_cost) if office_cost > 0 else 1.0
    priced = max(0.0, 1 - unpriced / calls)
    return int(100 * matched * priced)  # floor: never round 99.6% up to a perfect 100%


def _otel_quality(q, office_cost, unmapped_cost, unknown_room_cost, traces, unmapped, calls, unpriced, models):
    """The same checks for a report built from OpenTelemetry traces (--otel), in trace terms."""
    items = [{"key": "sessions", "label": "Traces with model calls", "value": f"{traces:,}", "ok": traces > 0,
              "tip": "" if traces else "No model calls in the trace files for this window: check the --otel "
                                       "paths, that inference spans carry gen_ai.usage.*, and the window."}]
    items.append({
        "key": "unmapped", "label": "Traces with calls outside any agent span",
        "value": f"{unmapped:,}" + (f" ({_pct(unmapped_cost, office_cost):.1f}% of spend)" if office_cost else ""),
        "ok": unmapped_cost <= 0.005 * office_cost,
        "tip": "Instrument agents with invoke_agent spans (gen_ai.agent.name) so their calls can be attributed."
               if unmapped_cost > 0.005 * office_cost else ""})
    if unknown_room_cost:
        items.append({
            "key": "unknown_room", "label": "Spend by agents with no known room",
            "value": f"{_pct(unknown_room_cost, office_cost):.1f}% of spend",
            "ok": unknown_room_cost <= 0.005 * office_cost,
            "tip": "Set service.name on the trace resource, or run agents inside an invoke_workflow span."})
    agent_level = q.get("calls_agent_level")
    if agent_level:
        items.append({"key": "agent_level", "label": "Agent spans counted as one call", "value": f"{agent_level:,}",
                      "ok": True, "tip": "",
                      "note": "Usage was reported only on the agent span, not on its model calls: counted once "
                              "and labeled by all of its tools."})
    unreadable = (q.get("otel_lines_unreadable") or 0) + (q.get("otel_spans_unreadable") or 0)
    if unreadable:
        items.append({"key": "unreadable", "label": "Unreadable trace lines or spans", "value": f"{unreadable:,}",
                      "ok": False, "tip": "Check that the files are OTLP/JSON (one export request per file or line)."})
    items.append(_unpriced_item(calls, unpriced, models,
                                "These count as $0; built-in prices cover most Claude, OpenAI and Gemini models. Add the others: " + PRICES_HINT + "."))
    return {"score_pct": _score(calls, office_cost, unmapped_cost, unpriced), "items": items,
            "estimates": [{"key": k, "text": t} for k, t in OTEL_ESTIMATES]}


def html_box(dq):
    """Small self-contained HTML fragment for the top of the report."""
    esc = html.escape
    score = "n/a" if dq["score_pct"] is None else f"{dq['score_pct']}%"
    rows = []
    for it in dq["items"]:
        mark = "&#10003;" if it["ok"] else "!"
        extra = it.get("tip") or it.get("note") or ""
        rows.append(f"<tr><td>{mark}</td><td>{esc(it['label'])}</td><td class=n>{esc(it['value'])}</td>"
                    f"<td class=note>{esc(extra)}</td></tr>")
    est = " ".join(esc(e["text"]) for e in dq["estimates"])
    return (f'<div class="dq"><b>Data quality: {score}</b>'
            f'<table>{"".join(rows)}</table><p class=note>Estimates: {est}</p></div>')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python3 -m tokensplit.quality report.json", file=sys.stderr)
        return 2
    with open(argv[0]) as fh:
        json.dump(data_quality(json.load(fh)), sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
