# SPDX-License-Identifier: Apache-2.0
"""Five-line plain-text summary of a report (for chat: the /tokensplit skill)."""


def period(r):
    label = (r.get("window") or {}).get("label")
    return label or f"Last {r.get('days')} days (to {str(r.get('generated', '?'))[:10]})"


def _pct(x, t):
    return 100.0 * x / t if t else 0.0


def _money(x):
    return f"${x:,.2f}" if x < 100 else f"${x:,.0f}"


def summary_lines(report, findings_fn=None):
    """Exactly five lines: totals, coordination vs work, other overhead, then two findings."""
    off = report["groups"]["office"]
    c = off["cost"]
    total = sum(c.values())
    tokens = sum(off["tokens"].values())
    coord = c["coordination"] + c["coordination_carry"]
    side = (report.get("side_costs") or {}).get("cost") or 0.0
    money = (f"{_money(total + side)} total at list API prices, of which {_money(side)} tool side costs "
             f"(web search fees and helper calls, outside the percentages)" if side
             else f"{_money(total)} at list API prices")
    lines = [
        f"{period(report)}: {money}, {off['calls']:,} model calls, "
        f"{tokens / 1e6:,.1f}M tokens.",
        f"Coordination {_pct(coord, total):.0f}% ({_pct(c['coordination'], total):.0f}% talking to the office, "
        f"{_pct(c['coordination_carry'], total):.0f}% re-reading that talk); work {_pct(c['work'], total):.0f}%.",
        f"Other: base overhead {_pct(c['base_overhead'], total):.0f}%, monitoring {_pct(c['monitoring'], total):.0f}%, "
        f"stall {_pct(c['stall'], total):.0f}%, waste {_pct(c['waste'], total):.0f}%.",
    ]
    found = list(findings_fn(report)) if findings_fn is not None and total > 0 else []
    texts = [f.get("text", "") for f in found if f.get("text")][:2]
    if not texts:
        texts = ["No finding stands out in this period." if total > 0 else "No model calls in this period."]
    while len(texts) < 2:
        texts.append("No other finding stands out.")
    lines += [f"{i}. {t}" for i, t in enumerate(texts, 1)]
    return lines
