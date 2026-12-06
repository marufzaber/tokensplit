# SPDX-License-Identifier: Apache-2.0
"""Data-quality box: how much of the report rests on complete data, and how to fix each gap.

``data_quality(report)`` reads the report.json dict written by profile.py and returns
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

UNMAPPED_PREFIX = "Unmapped"
HOUSEKEEPING_ROOM = "Isomux housekeeping"

ESTIMATES = [
    ("carry", "Coordination carry is estimated: coordination characters in the conversation times a "
              "tokens-per-character rate fitted per session, not measured per token."),
    ("base_overhead", "Base overhead is estimated from each session's first call: its input minus the "
                      "first prompt's length."),
    ("cost", "Dollars use list API prices from the price table and match Claude Code's own cost for the "
             "same calls; web search fees and Claude Code's helper calls are not in the transcripts and are "
             "left out."),
    ("split", "Token totals per call are exact; the split into buckets is rule-based."),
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
    hk = q.get("sessions_housekeeping")  # housekeeping sessions are also unmapped in profile.py
    unmapped = max(0, unmapped_all - hk) if hk is not None else unmapped_all
    calls, unpriced = q.get("calls", 0), q.get("calls_unpriced", 0)
    models = q.get("unpriced_models") or {}

    items = [{"key": "sessions", "label": "Sessions read", "value": f"{sessions:,}", "ok": sessions > 0,
              "tip": "" if sessions else "No transcripts in the window: check ~/.isomux/provider-homes "
                                         "exists and widen --days."}]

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
               "for the whole window." if unmapped_cost > 0.005 * office_cost else ""})

    if out_of_scope is not None:
        items.append({"key": "scope", "label": "Sessions outside your scope (skipped unread)",
                      "value": f"{out_of_scope:,}", "ok": True, "tip": "",
                      "note": "Other members' agents, plus sessions with no known agent; "
                              "office owners can use --scope all."})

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

    unpriced_value = f"{unpriced:,} of {calls:,} ({_pct(unpriced, calls):.1f}%)"
    if models:
        top = sorted(models.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        unpriced_value += ": " + ", ".join(m for m, _ in top)
    items.append({
        "key": "unpriced", "label": "Calls with no price", "value": unpriced_value, "ok": unpriced == 0,
        "tip": "These count as $0; add their models to the price table." if unpriced else ""})

    score = None
    if calls > 0:
        # With no priced spend at all, the priced factor (0) decides the score.
        matched = max(0.0, 1 - unmapped_cost / office_cost) if office_cost > 0 else 1.0
        priced = max(0.0, 1 - unpriced / calls)
        score = int(100 * matched * priced)  # floor: never round 99.6% up to a perfect 100%

    return {"score_pct": score, "items": items,
            "estimates": [{"key": k, "text": t} for k, t in ESTIMATES]}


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
