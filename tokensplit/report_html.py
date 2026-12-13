# SPDX-License-Identifier: Apache-2.0
"""Render a report dict (report.json) into a short, one-screen-first HTML report."""
import html, json

from .findings import findings
from .attribute import BUCKETS
from .otel import SOURCES as TRACE_SOURCES
from .pairs import other_label
from .pricing import price_words
from .quality import data_quality, html_box
from .summary import _money, _tokens, measure  # same number formats as the chat summary
from .words import plural

LABELS = {
    "work": ("Work", "#2a9d8f"),
    "coordination": ("Coordination", "#e76f51"),
    "coordination_carry": ("Coordination carry (re-read)", "#f4a261"),
    "base_overhead": ("Base overhead (system prompt)", "#8d99ae"),
    "monitoring": ("Monitoring", "#9b5de5"),
    "stall": ("Stall (repeated polling)", "#e9c46a"),
    "waste": ("Waste (repeats with nothing changed)", "#6d6875"),
}
ORDER = list(LABELS)


def pct(x, t):
    return 100.0 * x / t if t else 0.0


def bar(cost):
    t = sum(cost.values())
    segs = "".join(
        f'<div title="{LABELS[b][0]} {pct(cost[b], t):.1f}%" style="width:{pct(cost[b], t):.3f}%;background:{LABELS[b][1]}"></div>'
        for b in ORDER if cost[b] > 0)
    return f'<div class="bar">{segs}</div>'


def amount(x, m):
    return _money(x) if m == "cost" else f"{x / 1e3:,.1f}K tok"  # cents under $100, like the summary (#76)


def render_html(r):
    """Return the HTML report for a report dict (as loaded from report.json)."""
    g = r["groups"]
    off = g["office"]
    C = sum(off["cost"].values())
    T = sum(off["tokens"].values())
    M = measure(r)  # shares of dollars, or of tokens when nothing in the report has a price
    S = sum(off[M].values())
    what = "spend" if M == "cost" else "tokens"
    coord = off[M]["coordination"] + off[M]["coordination_carry"]

    agents = [(k[6:], v) for k, v in g.items() if k.startswith("agent:")]
    rooms = [(k[5:], v) for k, v in g.items() if k.startswith("room:")]

    def share(v):
        c = sum(v[M].values())
        return pct(v[M]["coordination"] + v[M]["coordination_carry"], c)

    legend = "".join(
        f'<span><i style="background:{LABELS[b][1]}"></i>{LABELS[b][0]} <b>{pct(off[M][b], S):.0f}%</b></span>'
        for b in ORDER)

    def row(name, v):
        c = sum(v[M].values())
        return (f"<tr><td>{html.escape(name)}</td><td class=n>{amount(c, M)}</td>"
                f"<td class=n>{share(v):.0f}%</td><td class=n>{pct(v[M]['work'], c):.0f}%</td>"
                f"<td style='width:40%'>{bar(v[M])}</td></tr>")

    def rows(items, n, noun):
        """The n biggest rows, then one "other (N <noun>s)" row for the rest, so the table adds up (#23)."""
        items = sorted(items, key=lambda kv: (-sum(kv[1][M].values()), kv[0]))
        out = [row(name, v) for name, v in items[:n]]
        if len(items) > n:
            rest = {m: {b: sum(v[m].get(b, 0.0) for _, v in items[n:]) for b in BUCKETS} for m in ("cost", "tokens")}
            out.append(row(other_label(len(items) - n, noun), rest))
        return "".join(out)

    pairs = sorted(r["pairs"].items(), key=lambda kv: (-kv[1][M], kv[0]))
    pair_rows = "".join(f"<tr><td>{html.escape(k)}</td><td class=n>{amount(v[M], M)}</td></tr>"
                        for k, v in pairs[:10])
    if len(pairs) > 10:
        n_rest = sum(v.get("pairs", 1) for _, v in pairs[10:])
        pair_rows += (f"<tr><td>{other_label(n_rest, 'pair')}</td>"
                      f"<td class=n>{amount(sum(v[M] for _, v in pairs[10:]), M)}</td></tr>")

    found = findings(r)
    finding_items = "".join(f"<li>{html.escape(f['text'])}</li>" for f in found) or \
        "<li>Nothing stands out: no rule found a pattern worth a finding in this window.</li>"
    dq_box = html_box(data_quality(r))
    ov = r.get("overrides")
    ov_sub = f" · {plural(ov['count'], 'override')} applied" if ov else ""
    ov_note = ""
    if ov:
        items = "".join(f"<li>{html.escape(x['kind'])}: <code>{html.escape(x['match'])}</code> → "
                        f"{html.escape(x['label'])} ({plural(x['hits'], 'match', 'matches')})</li>"
                        for x in ov["rules"])
        ov_note = (f"<details><summary>Overrides ({ov['count']}, from {html.escape(str(ov.get('source') or 'config'))})"
                   f"</summary><p class=note>User rules that replace the built-in labels.</p><ul class=note>{items}</ul></details>")
    period = (r.get("window") or {}).get("label") or f"Last {r['days']} days"
    if M == "tokens":
        period += " · shares of tokens: no prices for these models (see Calls with no price below)"
    if r.get("source") in TRACE_SOURCES:
        period += f" · from {TRACE_SOURCES[r['source']]} (base overhead, carry, waste and stall not measured)"
    isomux = not r.get("source")  # Isomux reports (and the demo) have no "source" key
    if r.get("source") == "codex":
        period += " · from Codex CLI rollouts (experimental)"
    if r.get("source") == "opencode":
        period += " · from OpenCode sessions (experimental)"
    method = (trace_method(r) if r.get("source") in TRACE_SOURCES else ISOMUX_METHOD if isomux
              else CODEX_METHOD if r.get("source") == "codex" else OPENCODE_METHOD if r.get("source") == "opencode"
              else CLAUDE_CODE_METHOD)
    method = method.replace("{PRICE_NOTE}", price_note(r)).replace("{SIDE_NOTE}", side_note(r))
    doc = f"""<!doctype html><meta charset=utf-8><title>Coordination report</title>
<style>
body{{font:15px/1.45 system-ui,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#222}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:#666;margin-bottom:16px}}
.big{{font-size:19px;margin:12px 0}} .bar{{display:flex;height:18px;border-radius:4px;overflow:hidden;background:#eee}}
.legend span{{display:inline-block;margin:6px 14px 0 0;font-size:13px}} .legend i{{display:inline-block;width:10px;height:10px;margin-right:5px;border-radius:2px}}
ol li{{margin:6px 0}} details{{margin:14px 0}} summary{{cursor:pointer;font-weight:600}}
table{{border-collapse:collapse;width:100%;font-size:13px;margin-top:8px}} td,th{{padding:4px 6px;border-bottom:1px solid #eee;text-align:left}} .n{{text-align:right}}
.note{{color:#666;font-size:12px}}
.dq{{border:1px solid #ddd;border-radius:6px;padding:8px 12px;margin:12px 0;font-size:13px}} .dq table{{margin-top:4px}} .dq p{{margin:6px 0 0}}
</style>
<h1>Where your {"office's" if isomux else "agents'"} tokens went</h1>
<div class=sub>{html.escape(period)} · {plural(off['calls'], 'model call')} · {_tokens(T)} tokens · {html.escape(side_sub(r, C))}{ov_sub}</div>
<div class=big><b>{pct(coord, S):.0f}%</b> of {what} was coordination: {pct(off[M]['coordination'], S):.0f}% agents talking to each other, plus {pct(off[M]['coordination_carry'], S):.0f}% re-reading that talk while working. <b>{pct(off[M]['work'], S):.0f}%</b> was real work.</div>
{bar(off[M])}<div class=legend>{legend}</div>
{dq_box}
<h3>Top findings</h3>
<ol>
{finding_items}
</ol>
<details><summary>Rooms</summary><table><tr><th>Room</th><th class=n>Spend</th><th class=n>Coord.</th><th class=n>Work</th><th></th></tr>{rows(rooms, 20, 'room')}</table></details>
<details><summary>Agents (top 20 by spend)</summary><table><tr><th>Agent | room</th><th class=n>Spend</th><th class=n>Coord.</th><th class=n>Work</th><th></th></tr>{rows(agents, 20, 'agent')}</table></details>
<details><summary>Who causes whom (top 10)</summary><p class=note>Spend in turns that started with a message from the first agent to the second.</p><table>{pair_rows}</table></details>
<details><summary>How this was measured</summary><p class=note>
{method}
</p></details>
{ov_note}"""
    return doc


ISOMUX_METHOD = """Each model call in the Claude Code transcripts (exact token counts) is matched to its agent through the Isomux logs and labeled by fixed rules.
Coordination: messages, task board, agent lookups, reading other agents, asks, reminders, spawning, handoff briefs, and reply-only turns started by another agent.
Carry: the coordination text still in a working call's conversation, in tokens. For each session, the growth of input tokens between consecutive calls is fitted against the characters added in between (least squares, so a fixed per-call overhead is not counted as text), which gives that session's tokens per character (default 0.44 when a session has fewer than 10 usable calls). Carry = coordination characters x that rate, at most the call's input above the base overhead. A call whose input drops below half of the previous one is a context reset (compaction): coordination text from before it no longer counts.
Commands that both work and coordinate count half and half. Showing results to a member counts as work.
Waste and stall count a tool call only when it repeats an earlier one with nothing changed in between (no edit, no command that changes files, no context reset): the same call with the same or a failed result, a near-identical retry that fails the same way, a file or web page read again, or the same web search. Retries after a usage limit, rate limit or outage are not waste. Rules, not judgment, so waste is a lower bound.
{PRICE_NOTE}
{SIDE_NOTE}Isomux housekeeping sessions (chat summaries) are counted as monitoring."""

# --claude-code (#68): no Isomux logs, no office API, no housekeeping sessions.
CLAUDE_CODE_METHOD = ISOMUX_METHOD.replace(
    "is matched to its agent through the Isomux logs and labeled by fixed rules.",
    "belongs to its session (\"main\"), sub-agent or teammate, and is labeled by fixed rules. Projects are "
    "the rooms.").replace(
    "Coordination: messages, task board, agent lookups, reading other agents, asks, reminders, spawning, handoff "
    "briefs, and reply-only turns started by another agent.",
    "Coordination: sub-agent and teammate calls, messages between teammates, scheduled wake-ups, and reply-only "
    "turns started by another agent.").replace(
    " Showing results to a member counts as work.", "").replace(
    "Isomux housekeeping sessions (chat summaries) are counted as monitoring.", "").rstrip()

# --codex (#114, experimental): Codex CLI rollouts, read with the same rules.
CODEX_METHOD = CLAUDE_CODE_METHOD.replace(
    "Each model call in the Claude Code transcripts (exact token counts) belongs to its session (\"main\"), "
    "sub-agent or teammate, and is labeled by fixed rules.",
    "Each model call in the Codex CLI rollouts (one usage record per call, exact token counts) belongs to its "
    "thread (\"main\") or sub-agent (by role), and is labeled by the same fixed rules as Claude Code: shell "
    "commands as Bash, Codex's own agent tools as coordination. A forked thread's copied history and a "
    "sub-agent's inherited context are not counted again. Experimental: built from Codex's source, not yet "
    "checked against real logs.").replace(
    "Coordination: sub-agent and teammate calls, messages between teammates, scheduled wake-ups, and reply-only "
    "turns started by another agent.",
    "Coordination: spawning and messaging Codex sub-agents, and reply-only turns started by another agent.").replace(
    "{SIDE_NOTE}", "Codex records no bill, so dollars are list API prices only; web searches are counted, "
    "not priced.\n")

# --opencode (#118, experimental): OpenCode's database, read with the same rules.
OPENCODE_METHOD = CLAUDE_CODE_METHOD.replace(
    "Each model call in the Claude Code transcripts (exact token counts) belongs to its session (\"main\"), "
    "sub-agent or teammate, and is labeled by fixed rules.",
    "Each model call in OpenCode's database (one row per step, exact token counts) belongs to its session "
    "(\"main\") or sub-agent (by agent), and is labeled by the same fixed rules as Claude Code: shell commands as "
    "Bash, spawning a sub-agent as coordination. A forked session's copied history is not counted again. Tool "
    "inputs and results are compared inside SQLite and never read. Experimental: built from OpenCode's source.").replace(
    "Coordination: sub-agent and teammate calls, messages between teammates, scheduled wake-ups, and reply-only "
    "turns started by another agent.",
    "Coordination: spawning OpenCode sub-agents, and reply-only turns started by another agent.").replace(
    "{SIDE_NOTE}", "Dollars are list API prices, not the cost OpenCode records (which follows your provider and "
    "plan).\n")

OTEL_METHOD = """Each model call is an inference span in the OpenTelemetry traces (gen_ai.usage.* token counts; agent spans never add the same tokens again) and belongs to its nearest invoke_agent span.
Coordination is counted only where the trace marks a hand-off: tools with gen_ai.transfer attributes or that run another agent, and plan spans. Other tools are work; a call with both counts half and half.
Who causes whom: spend of an agent started through another agent's hand-off.
Base overhead, coordination carry, waste and stall are not measured from traces and show as 0.
{PRICE_NOTE}"""


def side_sub(r, calls_cost):
    """The header's dollar part: transcript calls, plus Claude Code's side costs when known (#3)."""
    sc = r.get("side_costs") or {}
    side = sc.get("cost") or 0.0
    if not side:
        return f"≈{_money(calls_cost)} at {price_words(r.get('prices'))}"
    return (f"≈{_money(calls_cost + side)} total, of which ≈{_money(side)} tool side costs (web search fees "
            f"and helper calls, priced by Claude Code; not in the percentages)")


def side_note(r):
    """How side costs were measured, for the measurement section."""
    sc = r.get("side_costs")
    if sc is None:
        return ""
    return html.escape(
        "Tool side costs: Claude Code's own cost record per session also counts web search fees and helper "
        "calls (mostly Claude Haiku reading web pages) that have no message in the transcript. Side cost = "
        "the record's total minus the calls it covers at Claude Code's prices, spread over the window by "
        "those calls' spend in it. Claude Code writes the record now and then; each covers the calls written "
        "before it (sub-agent calls included), so side costs are as of each session's latest record. It is "
        "used only when that record matches the calls before it: "
        f"{plural(sc.get('sessions', 0), 'session')} did, {sc.get('sessions_unverified', 0):,} had no matching record "
        f"(their side costs are missing). Web search fees ≈${sc.get('web_search', 0):,.2f}, helper calls "
        f"≈${sc.get('helper_calls', 0):,.2f}.") + "\n"


def trace_method(r):
    if r.get("source") == "openai_agents":
        return ("OpenAI Agents SDK spans are first mapped onto the OpenTelemetry GenAI conventions: agent spans are "
                "agents, generation and response spans are model calls, function spans are tools and handoff spans "
                "are hand-offs.\n" + OTEL_METHOD)
    return OTEL_METHOD


def price_note(r):
    """Sentences on the price basis, from the report's "prices" block (absent in older reports)."""
    p = r.get("prices")
    if not p:
        return "Dollars use list API prices."
    src = "the built-in price table" if p.get("file") == "built-in" else f"the price file {p.get('file')} (laid over the built-in table)"
    over = p.get("overridden_models") or []
    over_txt = f" ({plural(len(over), 'model')} overridden: {', '.join(over)})" if over else ""
    what = "list API prices from" if p.get("file") == "built-in" else "the prices in"
    text = f"Dollars use {what} {src}, {'dated ' + p['as_of'] if p.get('as_of') else 'undated'}{over_txt}, per call. "
    if over:
        text += "Overridden prices can differ from what Claude Code charges. "
    else:
        text += ("They include Claude Haiku 5.5's higher rate above 100K prompt tokens and match Claude Code's own "
                 "cost for the same calls. ")
    if r.get("source"):  # the /isomux-usage comparison is for Isomux reports only (#68)
        return html.escape(text.rstrip())
    text += ("Isomux before v2026.12.8: its /isomux-usage shows higher lifetime dollars because it counts a "
             "resumed session's earlier cost again; its token totals match ours.")
    return html.escape(text)


def write_html(report, path):
    doc = render_html(report)
    with open(path, "w") as fh:
        fh.write(doc)


def render_file(src="report.json", dst="report.html"):
    with open(src) as fh:
        write_html(json.load(fh), dst)
