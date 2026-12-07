# SPDX-License-Identifier: Apache-2.0
"""Findings engine: turn a report.json dict into a few plain-language findings.

Each rule reads only the report data (no agent names are hard-coded) and returns at most one
finding: {"rule", "cost", "text", "evidence"}. ``cost`` is the dollar amount the finding is about
and is used to rank findings; ``evidence`` holds the numbers behind the sentence.

Input: the report dict written by `tokensplit report`, i.e.
  groups:   {"office": G, "room:<room>": G, "agent:<name> | <room>": G}
            where G = {"cost": {bucket: $}, "tokens": {bucket: n}, "calls": n}
  pairs:    {"<sender name> -> <receiver name>": {"cost": $, "tokens": n}}
            past the biggest pairs, "<sender> -> other (N agents)" rows with "pairs": N (pairs.py)
  stall_clusters (optional): [{"agent": "<name> | <room>", "what": str, "count": n, "cost": $}]
            one entry per run of the same tool call repeated with identical results. ``what`` is
            only the tool and program, e.g. "Bash: gh" or "Monitor", never the command text: the
            report holds numbers and agent names, not conversation text. Anything that does not
            look like that is not shown.
"""
import json
import re
import sys

# Placeholder "agents" that the report creates for sessions it cannot map to a real agent.
HOUSEKEEPING_ROOM = "Isomux housekeeping"
UNMAPPED_PREFIX = "Unmapped"

DEFAULT_TOP = 5
DEFAULT_MIN_AGENT_SHARE = 0.02  # agents below 2% of office spend are too small to call out
MIN_FINDING_COST = 0.005  # findings about less than a cent are noise

# "Tool" or "Tool: program", short, no spaces inside either part.
SAFE_WHAT = re.compile(r"^[A-Za-z_][\w.-]{0,40}(?:: [\w.+-]{1,30})?$")


def _total(g):
    return sum((g or {}).get("cost", {}).values())


def _coord(g):
    c = g.get("cost", {})
    return c.get("coordination", 0.0) + c.get("coordination_carry", 0.0)


def money(x):
    if abs(x) >= 10:
        return f"${x:,.0f}"
    if 0 < abs(x) < 0.01:
        return "<$0.01"
    return f"${x:,.2f}"


def pct(x, t):
    return 100.0 * x / t if t else 0.0


def _agent_label(key):
    """'Name | Room' -> 'Name (Room)'."""
    name, sep, room = key.partition(" | ")
    return f"{name} ({room})" if sep and room and room != "?" else name


def _real_agents(report):
    out = []
    for k, g in (report.get("groups") or {}).items():
        if not k.startswith("agent:"):
            continue
        key = k[len("agent:"):]
        name, _, room = key.partition(" | ")
        if room == HOUSEKEEPING_ROOM or name.startswith(UNMAPPED_PREFIX):
            continue
        out.append((key, g))
    return out


def _big_agents(report, office_cost, min_share):
    floor = office_cost * min_share
    return [(k, g) for k, g in _real_agents(report) if _total(g) > 0 and _total(g) >= floor]


# ---- rules -------------------------------------------------------------------------------------

def _pairs(report):
    """(sender, receiver, cost) for pairs between two different agents."""
    out = []
    for k, v in (report.get("pairs") or {}).items():
        sender, sep, receiver = k.partition(" -> ")
        if sep and sender != receiver:
            out.append((sender, receiver, v.get("cost", 0.0)))
    return out


def rule_agent_triggered(report, office_cost, **_):
    started = sum(c for _, _, c in _pairs(report))
    if started <= 0:
        return None
    share = pct(started, office_cost)
    return {
        "rule": "agent_triggered_share",
        "cost": started,
        "text": f"{share:.0f}% of all spend ({money(started)}) happened in turns started by another "
                f"agent's message, not by a human.",
        "evidence": {"agent_triggered_cost": started, "office_cost": office_cost, "share_pct": share},
    }


def rule_coordination_heavy(report, office_cost, min_share=DEFAULT_MIN_AGENT_SHARE, **_):
    office_share = pct(_coord(report["groups"]["office"]), office_cost)
    rows = []
    for key, g in _big_agents(report, office_cost, min_share):
        t = _total(g)
        s = pct(_coord(g), t)
        if s > office_share:
            rows.append({"agent": key, "share_pct": s, "coordination_cost": _coord(g), "spend": t})
    if not rows:
        return None
    rows.sort(key=lambda r: (-r["share_pct"], -r["spend"], r["agent"]))
    rows = rows[:3]
    first = rows[0]
    text = (f"{_agent_label(first['agent'])} spent {first['share_pct']:.0f}% of its "
            f"{money(first['spend'])} on coordination, the highest among agents with at least "
            f"{100 * min_share:.0f}% of spend ({'average for all agents' if report.get('source') else 'office average'} "
            f"{office_share:.0f}%).")
    if len(rows) > 1:
        rest = ", ".join(f"{_agent_label(r['agent'])} {r['share_pct']:.0f}%" for r in rows[1:])
        text += f" Next highest: {rest}."
    return {
        "rule": "coordination_heavy_agents",
        "cost": sum(r["coordination_cost"] for r in rows),
        "text": text,
        "evidence": {"agents": rows, "office_share_pct": office_share, "min_agent_share": min_share},
    }


def rule_top_senders(report, office_cost, **_):
    by_sender = {}
    for sender, receiver, cost in _pairs(report):
        s = by_sender.setdefault(sender, {"sender": sender, "cost": 0.0, "receivers": {}})
        s["cost"] += cost
        s["receivers"][receiver] = s["receivers"].get(receiver, 0.0) + cost
    senders = sorted((s for s in by_sender.values() if s["cost"] > 0), key=lambda s: (-s["cost"], s["sender"]))
    if not senders:
        return None
    top = senders[:3]
    for s in top:
        # A folded "other (N agents)" row is several receivers: name a single agent when there is one.
        s["top_receiver"], s["top_receiver_cost"] = min(
            s["receivers"].items(), key=lambda kv: (kv[0].startswith("other ("), -kv[1], kv[0]))
    first = top[0]
    text = (f"Messages from {first['sender']} started {money(first['cost'])} of spend in the agents it messaged "
            f"({pct(first['cost'], office_cost):.0f}% of all spend), most of it in "
            f"{first['top_receiver']} ({money(first['top_receiver_cost'])}).")
    if len(top) > 1:
        text += " Next biggest senders: " + ", ".join(f"{s['sender']} ({money(s['cost'])})" for s in top[1:]) + "."
    return {
        "rule": "top_senders",
        "cost": first["cost"],
        "text": text,
        "evidence": {"senders": [{k: s[k] for k in ("sender", "cost", "top_receiver", "top_receiver_cost")}
                                 for s in top]},
    }


def rule_stalls(report, office_cost, min_share=DEFAULT_MIN_AGENT_SHARE, **_):
    clusters = report.get("stall_clusters")
    if clusters:
        # Keep only known fields, so stray text in report.json never reaches the findings.
        clusters = [{"agent": str(c.get("agent", "")), "count": int(c.get("count", 0) or 0),
                     "cost": float(c.get("cost", 0) or 0),
                     "what": c.get("what") if SAFE_WHAT.match(str(c.get("what") or "")) else None}
                    for c in clusters if isinstance(c, dict)]
        cl = sorted((c for c in clusters if c["cost"] > 0),
                    key=lambda c: (-c["cost"], -c["count"], c["agent"]))
        if not cl:
            return None
        top = cl[:3]
        c = top[0]
        what = f"the same `{c['what']}` call" if c["what"] else "the same call"
        text = (f"{_agent_label(c['agent'])} repeated {what} {c['count']} times with no new result, "
                f"about {money(c['cost'])}.")
        if len(cl) > 1:
            text += (f" All {len(cl)} stall clusters cost {money(sum(x['cost'] for x in cl))}.")
        return {
            "rule": "stall_clusters",
            "cost": c["cost"],
            "text": text,
            "evidence": {"clusters": top, "cluster_count": len(cl),
                         "clusters_cost": sum(x["cost"] for x in cl)},
        }
    # Fallback while report.json has no stall_clusters: per-agent stall spend.
    rows = [{"agent": k, "stall_cost": g.get("cost", {}).get("stall", 0.0), "spend": _total(g)}
            for k, g in _big_agents(report, office_cost, min_share)]
    rows = sorted((r for r in rows if r["stall_cost"] > 0), key=lambda r: (-r["stall_cost"], r["agent"]))
    if not rows:
        return None
    r = rows[0]
    return {
        "rule": "stall_clusters",
        "cost": r["stall_cost"],
        "text": f"{_agent_label(r['agent'])} spent {money(r['stall_cost'])} "
                f"({pct(r['stall_cost'], r['spend']):.0f}% of its spend) polling the same thing with no new result.",
        "evidence": {"agents": rows[:3], "source": "per-agent stall bucket (no stall_clusters in report)"},
    }


def rule_carry_exceeds_direct(report, office_cost, min_share=DEFAULT_MIN_AGENT_SHARE, **_):
    rows = []
    for key, g in _big_agents(report, office_cost, min_share):
        c = g.get("cost", {})
        carry, direct = c.get("coordination_carry", 0.0), c.get("coordination", 0.0)
        if carry > direct:
            rows.append({"agent": key, "carry_cost": carry, "direct_cost": direct})
    if not rows:
        return None
    rows.sort(key=lambda r: (-(r["carry_cost"] - r["direct_cost"]), r["agent"]))
    r = rows[0]
    text = (f"{_agent_label(r['agent'])} paid {money(r['carry_cost'])} to re-read old coordination text, "
            f"more than the {money(r['direct_cost'])} it spent coordinating directly: long sessions keep "
            f"paying for past talk.")
    if len(rows) > 1:
        text += f" {len(rows) - 1} other agent{'s' if len(rows) > 2 else ''} show the same pattern."
    return {
        "rule": "carry_exceeds_direct",
        "cost": r["carry_cost"],
        "text": text,
        "evidence": {"agents": rows[:5], "agent_count": len(rows)},
    }


RULES = [rule_agent_triggered, rule_coordination_heavy, rule_top_senders, rule_stalls, rule_carry_exceeds_direct]


def findings(report, top=DEFAULT_TOP, min_agent_share=DEFAULT_MIN_AGENT_SHARE):
    """Return up to ``top`` findings, most expensive first. Never raises on a well-formed report."""
    office = (report.get("groups") or {}).get("office")
    office_cost = _total(office)
    if not office or office_cost <= 0:
        return []
    out = []
    for rule in RULES:
        f = rule(report, office_cost, min_share=min_agent_share)
        if f and f["cost"] >= MIN_FINDING_COST:
            out.append(f)
    out.sort(key=lambda f: (-f["cost"], f["rule"]))
    return out[:top]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python3 -m tokensplit.findings report.json", file=sys.stderr)
        return 2
    with open(argv[0]) as fh:
        report = json.load(fh)
    json.dump(findings(report), sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
