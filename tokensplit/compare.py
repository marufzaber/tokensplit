# SPDX-License-Identifier: Apache-2.0
"""Compare two report.json files: total change, each bucket's share, findings that appeared or disappeared."""
from .attribute import BUCKETS
from .summary import measure

NAMES = {
    "work": "Work", "coordination": "Coordination", "coordination_carry": "Coordination carry",
    "base_overhead": "Base overhead", "monitoring": "Monitoring", "stall": "Stall", "waste": "Waste",
}


def period(r):
    w = r.get("window") or {}
    if w.get("label"):
        return w["label"]
    return f"{r.get('days')} days to {str(r.get('generated', '?'))[:10]}"


def subject(f):
    """Who a finding is about: the first sender or agent in its evidence, or None (office-wide)."""
    ev = f.get("evidence") or {}
    for key, field in (("senders", "sender"), ("agents", "agent"), ("clusters", "agent")):
        rows = ev.get(key)
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return rows[0].get(field)
    return None


def _findings(r, findings_fn):
    """{(rule, subject): finding}, computed with findings_fn (all rules, no top-N cut) when given,
    else from the report's own "findings" list. A finding about a different agent is a different finding."""
    fs = findings_fn(r) if findings_fn is not None else r.get("findings")
    if fs is None:
        return None
    return {(f["rule"], subject(f)): f for f in fs}


def _change(a, b):
    return (b - a) / a * 100 if a else None


def compare(a, b, findings_fn=None):
    """Return a dict describing how report b differs from report a."""
    ca, cb = a["groups"]["office"]["cost"], b["groups"]["office"]["cost"]
    ta, tb = sum(ca.values()), sum(cb.values())
    tok_a = sum(a["groups"]["office"]["tokens"].values())
    tok_b = sum(b["groups"]["office"]["tokens"].values())
    # shares of dollars, or of tokens when neither report has any priced spend
    basis = "tokens" if measure(a) == "tokens" and measure(b) == "tokens" else "cost"
    sha, shb = a["groups"]["office"][basis], b["groups"]["office"][basis]
    sta, stb = sum(sha.values()), sum(shb.values())
    buckets = []
    for k in BUCKETS:
        sa = sha[k] / sta * 100 if sta else 0.0
        sb = shb[k] / stb * 100 if stb else 0.0
        buckets.append({"bucket": k, "cost_a": ca[k], "cost_b": cb[k], "share_a": sa, "share_b": sb,
                        "share_change_pts": sb - sa})
    res = {
        "a": {"period": period(a), "cost": ta, "calls": a["groups"]["office"]["calls"], "tokens": tok_a},
        "b": {"period": period(b), "cost": tb, "calls": b["groups"]["office"]["calls"], "tokens": tok_b},
        "cost_change_pct": _change(ta, tb),
        "share_basis": basis,
        "buckets": buckets,
    }
    fa, fb = _findings(a, findings_fn), _findings(b, findings_fn)
    if fa is None or fb is None:
        res["findings"] = None
    else:
        res["findings"] = {
            "appeared": [fb[k] for k in fb if k not in fa],
            "disappeared": [fa[k] for k in fa if k not in fb],
            "still_present": [{"rule": k[0], "subject": k[1], "text": fb[k].get("text", k[0]),
                               "cost_a": fa[k].get("cost"), "cost_b": fb[k].get("cost")} for k in fb if k in fa],
        }
    return res


def _pct(x):
    return "n/a" if x is None else f"{x:+.1f}%"


def to_text(c):
    a, b = c["a"], c["b"]
    lines = [
        f"A: {a['period']}",
        f"B: {b['period']}",
        "",
        f"Total spend  ${a['cost']:,.2f} -> ${b['cost']:,.2f} ({_pct(c['cost_change_pct'])})",
        f"Model calls  {a['calls']:,} -> {b['calls']:,} ({_pct(_change(a['calls'], b['calls']))})",
        f"Tokens       {a['tokens'] / 1e6:,.1f}M -> {b['tokens'] / 1e6:,.1f}M ({_pct(_change(a['tokens'], b['tokens']))})",
        "",
        ("Share of spend       A        B     change      $A -> $B" if c.get("share_basis", "cost") == "cost" else
         "Share of tokens      A        B     change      $A -> $B   (no prices for these models)"),
    ]
    for x in c["buckets"]:
        lines.append(f"{NAMES[x['bucket']]:<18} {x['share_a']:5.1f}%   {x['share_b']:5.1f}%  {x['share_change_pts']:+6.1f} pts"
                     f"   ${x['cost_a']:,.2f} -> ${x['cost_b']:,.2f}")
    f = c["findings"]
    lines.append("")
    if f is None:
        lines.append("Findings: not available for these reports.")
    else:
        lines.append(f"Findings: {len(f['appeared'])} appeared, {len(f['disappeared'])} disappeared, "
                     f"{len(f['still_present'])} still present.")
        lines += [f"  + {x.get('text', x['rule'])}" for x in f["appeared"]]
        lines += [f"  - {x.get('text', x['rule'])}" for x in f["disappeared"]]
        for x in f["still_present"]:
            money = (f" (${x['cost_a']:,.2f} -> ${x['cost_b']:,.2f})"
                     if isinstance(x["cost_a"], (int, float)) and isinstance(x["cost_b"], (int, float)) else "")
            lines.append(f"  = {x['text']}{money}")
    return "\n".join(lines) + "\n"
