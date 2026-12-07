# SPDX-License-Identifier: Apache-2.0
"""Five-line plain-text summary of a report (for chat: the /tokensplit skill)."""
from .pricing import price_words

from .words import plural


def period(r):
    label = (r.get("window") or {}).get("label")
    return label or f"Last {r.get('days')} days (to {str(r.get('generated', '?'))[:10]})"


def measure(r):
    """"cost" for shares of dollars; "tokens" when the report has tokens but no priced spend at all
    (for example a trace source whose models are not in the price table)."""
    off = (r.get("groups") or {}).get("office") or {}
    if sum((off.get("cost") or {}).values()) > 0 or not sum((off.get("tokens") or {}).values()):
        return "cost"
    return "tokens"


def _pct(x, t):
    return 100.0 * x / t if t else 0.0


def _money(x):
    return f"${x:,.2f}" if x < 100 else f"${x:,.0f}"


def _tokens(t):
    """Token count for the chat summary and the HTML header (#2): exact under 100K, then millions with
    one decimal under 10M and none above."""
    if t < 100_000:
        return f"{t:,.0f}"
    return f"{t / 1e6:,.1f}M" if t < 10_000_000 else f"{t / 1e6:,.0f}M"


def summary_lines(report, findings_fn=None):
    """Exactly five lines: totals, coordination vs work, other overhead, then two findings.

    Shares are of dollars; when the report has calls but no priced spend (models missing from the
    price table, e.g. a trace source), they are shares of tokens and the first line says so."""
    off = report["groups"]["office"]
    total = sum(off["cost"].values())
    tokens = sum(off["tokens"].values())
    calls = off.get("calls", 0)
    m = measure(report)
    c = off[m]
    base = sum(c.values())
    coord = c["coordination"] + c["coordination_carry"]
    side = (report.get("side_costs") or {}).get("cost") or 0.0
    at = price_words(report.get("prices"))
    money = (f"{_money(total + side)} total at {at}, of which {_money(side)} tool side costs "
             f"(web search fees and helper calls, outside the percentages)" if side
             else f"{_money(total)} at {at}")
    if m == "cost":
        first = f"{period(report)}: {money}, {plural(calls, 'model call')}, {_tokens(tokens)} tokens."
    else:  # nothing has a price: no "$0.00", which reads as free (#69)
        first = (f"{period(report)}: {plural(calls, 'model call')}, {_tokens(tokens)} tokens (no prices for these models, "
                 f"so shares below are of tokens; `tokensplit prices MODEL` writes a price file to fill in).")
    lines = [
        first,
        f"Coordination {_pct(coord, base):.0f}% ({_pct(c['coordination'], base):.0f}% talking to each other, "
        f"{_pct(c['coordination_carry'], base):.0f}% re-reading that talk); work {_pct(c['work'], base):.0f}%.",
        f"Other: base overhead {_pct(c['base_overhead'], base):.0f}%, monitoring {_pct(c['monitoring'], base):.0f}%, "
        f"stall {_pct(c['stall'], base):.0f}%, waste {_pct(c['waste'], base):.0f}%.",
    ]
    found = list(findings_fn(report)) if findings_fn is not None and calls > 0 else []
    texts = [f.get("text", "") for f in found if f.get("text")][:2]
    if not texts:
        texts = ["No finding stands out in this period." if calls > 0 else "No model calls in this period."]
    while len(texts) < 2:
        texts.append("No other finding stands out.")
    lines += [f"{i}. {t}" for i, t in enumerate(texts, 1)]
    return lines
