# SPDX-License-Identifier: Apache-2.0
"""Budgets (#88): spend and coordination limits that `tokensplit check` tests a report against.

In tokensplit.toml (or the same structure in tokensplit.json):

    [budget]
    day_usd = 50              # whole office: spend in the last 24 hours
    hour_usd = 10             # whole office: spend in the last hour
    max_coordination = 0.30   # whole office: coordination share in the last 24 hours
    stalls = true             # stalls in progress are OVER lines (the default; false turns them off)

    [budget.room."Backend"]
    day_usd = 20

    [budget.agent."Reviewer"]
    day_usd = 5
    max_coordination = 0.50

- Spend is the model calls at list API prices, as in the report's buckets; tool side costs (web
  search fees, helper calls) are not counted, since they cannot be split by room or agent.
  `day_usd` is per 24 hours: with `check --hours N` the limit is day_usd * N / 24. `hour_usd` is
  always the last 60 minutes, whatever --hours says.
- Stalls in progress (#100) are the ones `watch` lists: an agent whose last STALL_RUN settled calls
  are stall or waste, with a cluster of at least STALL_RUN repeated calls, the last in the last 5
  minutes. Isomux and Claude Code only (traces have no stall measure).
- The coordination share is coordination plus coordination carry, over all buckets, as in the
  summary's "Coordination N%": of dollars, or of tokens when nothing in the report has a price.
- Names match the report's room and agent names, ignoring case. An agent name covers that agent in
  every room; "Agent | Room" names one. A name with no calls in the window is a warning, not an error.
"""
import math

from .pairs import is_other

LIMITS = ("day_usd", "hour_usd", "max_coordination")
SPEND = ("day_usd", "hour_usd")
OPTIONS = ("stalls",)
SCOPES = ("room", "agent")
COORD = ("coordination", "coordination_carry")


class BudgetError(ValueError):
    pass


# --- the [budget] section ------------------------------------------------------------------------

def _number(where, key, v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v):
        raise BudgetError(f"{where} {key} = {v!r}: must be a number")
    if key in SPEND and v <= 0:
        raise BudgetError(f"{where} {key} = {v!r}: must be more than 0")
    if key == "max_coordination" and not 0 < v <= 1:
        raise BudgetError(f"{where} max_coordination = {v!r}: must be a share between 0 and 1 (0.30 = 30%)")
    return float(v)


def _limits(where, table):
    if not isinstance(table, dict):
        raise BudgetError(f"{where} must be a table")
    out = []
    for key, v in table.items():
        if key not in LIMITS:
            raise BudgetError(f"{where}: unknown key {key!r} (expected {', '.join(LIMITS)})")
        out.append((key, _number(where, key, v)))
    return out


def parse(section):
    """[(scope, name, kind, limit)] from the [budget] table; scope is office, room or agent."""
    if section is None:
        return []
    if not isinstance(section, dict):
        raise BudgetError("[budget] must be a table")
    options(section)  # validates them
    limits = [("office", None, k, v) for k, v in _limits("[budget]", {k: v for k, v in section.items()
                                                                       if k not in SCOPES + OPTIONS})]
    for scope in SCOPES:
        names = section.get(scope, {})
        if not isinstance(names, dict):
            raise BudgetError(f"[budget.{scope}] must hold tables like [budget.{scope}.\"Name\"]")
        for name, table in names.items():
            where = f"[budget.{scope}.{name!r}]"
            if not isinstance(name, str) or not name.strip():
                raise BudgetError(f"[budget.{scope}]: empty name")
            found = _limits(where, table)
            if not found:
                raise BudgetError(f"{where} has no limit ({', '.join(LIMITS)})")
            limits += [(scope, name, k, v) for k, v in found]
    return limits


def options(section):
    """{"stalls": bool} from the [budget] table (stalls default to on)."""
    section = section or {}
    stalls = section.get("stalls", True)
    if not isinstance(stalls, bool):
        raise BudgetError(f"[budget] stalls = {stalls!r}: must be true or false")
    return {"stalls": stalls}


# --- checking a report ------------------------------------------------------------------------------

def _add(acc, g):
    for m in ("cost", "tokens"):
        for b, x in (g.get(m) or {}).items():
            acc[m][b] = acc[m].get(b, 0.0) + x
    acc["calls"] += g.get("calls", 0)


def _agent_parts(key):
    """("Agent", "Room") from "agent:Agent | Room"."""
    name, _, room = key[len("agent:"):].partition(" | ")
    return name, room


def _members(report, scope, name):
    """[(group key, group)] the limit covers."""
    groups = report.get("groups") or {}
    if scope == "office":
        return [("office", groups.get("office") or {})]
    want = name.casefold()
    if scope == "room":
        return [(k, g) for k, g in groups.items() if k.startswith("room:") and k[5:].casefold() == want]
    out = []
    for k, g in groups.items():
        if k.startswith("agent:"):
            agent, room = _agent_parts(k)
            if agent.casefold() == want or f"{agent} | {room}".casefold() == want:
                out.append((k, g))
    return out


def _share(g, measure):
    total = sum((g.get(measure) or {}).values())
    return (sum((g.get(measure) or {}).get(b, 0.0) for b in COORD) / total) if total else 0.0


def _agents_in(report, room=None):
    for k, g in (report.get("groups") or {}).items():
        if k.startswith("agent:"):
            agent, r = _agent_parts(k)
            if room is None or r.casefold() == room.casefold():
                yield agent, r, g


def _contributor(report, scope, name, kind, members, measure):
    """The biggest contributor to an OVER limit, as {"kind", "name", "value"}, or None."""
    def biggest_agent(room):
        best = None
        for agent, r, g in _agents_in(report, room):
            x = sum((g.get(measure) or {}).get(b, 0.0) for b in COORD) if kind == "max_coordination" \
                else sum((g.get("cost") or {}).values())
            if x > 0 and (best is None or x > best[0]):
                best = (x, agent, r)
        return best and {"kind": "agent", "name": f"{best[1]} ({best[2]})" if best[2] else best[1], "value": best[0],
                         "agent": best[1], "room": best[2]}

    if scope == "office":
        return biggest_agent(None)
    if scope == "room":
        return biggest_agent(name)
    # an agent: the other agent whose messages started the most of its spend. Pairs cover only turns
    # started by another agent, so this is often a small part of the total: "of" carries the total.
    agents = {_agent_parts(k)[0].casefold() for k, _ in members}
    use = "cost" if kind in SPEND or measure == "cost" else "tokens"
    best = None
    for pair, v in (report.get("pairs") or {}).items():
        sender, _, receiver = pair.partition(" -> ")
        if receiver.casefold() in agents and sender.casefold() not in agents and not is_other(sender):
            x = v.get(use, 0.0)
            if x > 0 and (best is None or x > best[0]):
                best = (x, sender)
    if not best:
        return None
    total = 0.0
    for _, g in members:
        total += sum((g.get(use) or {}).values())
    return {"kind": "sender", "name": best[1], "value": best[0], "of": total, "agent": best[1]}


def evaluate(report, limits, hours=24.0, hour_report=None):
    """(results, warnings). Each result: scope, name, kind, limit, value, status (OK, OVER or
    UNPRICED), measure, contributor (for OVER) and note. hour_usd limits are tested on hour_report,
    a report of the last 60 minutes (required when there are hour_usd limits)."""
    from .summary import measure as report_measure
    results, warnings = [], []
    for scope, name, kind, limit in limits:
        rep = hour_report if kind == "hour_usd" else report
        span = 1.0 if kind == "hour_usd" else hours
        measure = report_measure(rep)
        members = _members(rep, scope, name)
        acc = {"cost": {}, "tokens": {}, "calls": 0}
        for _, g in members:
            _add(acc, g)
        note = None
        if scope != "office" and not acc["calls"] and not _members(report, scope, name):
            a = "an" if scope == "agent" else "a"
            note = f"no calls by {a} {scope} named {name!r} in this window; check the name against the report"
            warnings.append(f"no calls by {a} {scope} named {name!r} in the last {_hours(hours)}; "
                            "check the name against the report")
        if kind in SPEND:
            limit_window = limit * span / 24.0 if kind == "day_usd" else limit
            value = sum(acc["cost"].values())
            if measure == "tokens" and acc["calls"]:
                status = "UNPRICED"
                note = "no prices for these models: spend cannot be checked (`tokensplit prices MODEL`)"
            else:
                status = "OVER" if value > limit_window + 1e-9 else "OK"
        else:
            limit_window = limit
            value = _share(acc, measure)
            status = "OVER" if value > limit + 1e-9 else "OK"
        contributor = _contributor(rep, scope, name, kind, members, measure) if status == "OVER" else None
        results.append({"scope": scope, "name": name, "kind": kind, "limit": limit, "limit_window": limit_window,
                        "value": value, "status": status, "measure": "cost" if kind in SPEND else measure,
                        "contributor": contributor, "note": note})
    return results, warnings


def stall_results(frame, now_ms):
    """OVER results of kind "stall" from a live frame (live.build_frame): one per stall in progress."""
    out = []
    for c in frame.get("stalls") or []:
        out.append({"scope": "agent", "name": c["agent"], "room": c["room"], "kind": "stall", "status": "OVER",
                    "what": c["what"], "count": c["count"], "cost": c["cost"],
                    "minutes": max(0.0, (now_ms - c["first"]) / 60000), "contributor": None, "note": None})
    return out


def add_ids(results, agents):
    """Isomux: put the office API's agent_id and room_id on each result (and on its contributor) that
    names one agent or room. `agents`: {agent id: {"name", "room", "room_id"}} from sources.load_agents.
    An agent name found in several rooms gets "agents": [{agent_id, room_id}] instead."""
    by_name, by_pair, rooms = {}, {}, {}
    for aid, info in agents.items():
        name, room = (info.get("name") or "").casefold(), (info.get("room") or "").casefold()
        by_name.setdefault(name, []).append((aid, info.get("room_id")))
        by_pair[(name, room)] = (aid, info.get("room_id"))
        if info.get("room_id") and not room.endswith(" (killed)"):
            rooms.setdefault(room, info.get("room_id"))

    def one(name, room=None):
        name = (name or "").casefold()
        if room is not None:
            return [by_pair[(name, room.casefold())]] if (name, room.casefold()) in by_pair else []
        if " | " in name:
            n, _, r = name.partition(" | ")
            return [by_pair[(n, r)]] if (n, r) in by_pair else []
        return by_name.get(name, [])

    for r in results:
        if r["scope"] == "room":
            r["room_id"] = rooms.get(r["name"].casefold())
        elif r["scope"] == "agent":
            found = one(r["name"], r.get("room"))
            r["agent_id"], r["room_id"] = found[0] if len(found) == 1 else (None, None)
            if len(found) > 1:
                r["agents"] = [{"agent_id": a, "room_id": rid} for a, rid in found]
        c = r.get("contributor")
        if c and c.get("agent"):
            found = one(c["agent"], c.get("room"))
            c["agent_id"], c["room_id"] = found[0] if len(found) == 1 else (None, None)
    return results


def exit_code(results):
    if any(r["status"] == "OVER" for r in results):
        return 2
    if any(r["status"] == "UNPRICED" for r in results):
        return 1
    return 0


# --- text ---------------------------------------------------------------------------------------------

def _money(x):
    return f"${x:,.2f}" if x < 100 else f"${x:,.0f}"


def _hours(h):
    return f"{h:g} hours" if h != 1 else "hour"


def _who(r):
    return "office" if r["scope"] == "office" else f"{r['scope']} {r['name']}"


def line(r, hours):
    if r["kind"] == "stall":
        who = f"agent {r['name']}" + (f" ({r['room']})" if r.get("room") and r["room"] != "?" else "")
        mins = f"{r['minutes']:.0f} min" if r["minutes"] >= 1 else "under a minute"
        return (f"OVER {who}: stalled for {mins}, {r['count']} repeated {r['what']} calls with nothing new "
                f"({_money(r['cost'])}).")
    if r["kind"] == "hour_usd":
        what = f"spend {_money(r['value'])} in the last hour, limit {_money(r['limit'])}"
    elif r["kind"] == "day_usd":
        what = (f"spend {_money(r['value'])} in the last {_hours(hours)}, limit {_money(r['limit_window'])}"
                + (f" ({_money(r['limit'])}/day)" if hours != 24 else ""))
    else:
        of = "" if r["measure"] == "cost" else " of tokens"
        what = f"coordination {100 * r['value']:.0f}%{of}, limit {100 * r['limit']:.0f}%"
    text = f"{r['status']:<4} {_who(r)}: {what}."
    c = r.get("contributor")
    if c:
        amount = (_money(c["value"]) if r["kind"] in SPEND or r["measure"] == "cost"
                  else f"{c['value']:,.0f} tokens")
        if c["kind"] == "sender":
            of = _money(c["of"]) if r["kind"] in SPEND or r["measure"] == "cost" else f"{c['of']:,.0f} tokens"
            if c["of"] and c["value"] > c["of"] / 2:
                text += f" Most of it started by messages from {c['name']} ({amount} of {of})."
            else:
                text += f" Biggest agent sender: {c['name']} started {amount} of {of}."
        elif r["kind"] == "max_coordination":
            text += f" Biggest: {c['name']}, {amount} of coordination."
        else:
            text += f" Biggest: {c['name']}, {amount}."
    if r.get("note"):
        text += f" ({r['note']})"
    return text


# --- check --init ---------------------------------------------------------------------------------------

def _round_up_money(x):
    """Up to two significant digits: 37.2 -> 38, 3.21 -> 3.3, 0.042 -> 0.05."""
    if x <= 0:
        return 1.0
    step = 10 ** (math.floor(math.log10(x)) - 1)
    v = math.ceil(x / step - 1e-9) * step
    return max(0.01, math.ceil(round(v * 100, 6)) / 100)  # whole cents, still rounded up


def _round_up_share(x):
    return min(1.0, math.ceil(x * 20 - 1e-9) / 20) if x > 0 else 0.05


def _fmt(x):
    return f"{x:g}" if x >= 1 else f"{x:.2f}"


def _key(name):
    """A TOML basic-string key."""
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def init_text(report, days, top=3):
    """A commented [budget] section from a report of the last `days` days."""
    from .summary import measure as report_measure, period
    measure = report_measure(report)
    priced = measure == "cost"
    off = (report.get("groups") or {}).get("office") or {}
    per_day = sum((off.get("cost") or {}).values()) / days
    share = _share(off, measure)
    lines = [f"# Budgets for `tokensplit check`, from {period(report)}: the office spent "
             + (f"{_money(per_day)} a day on average" if priced else "(no prices for these models)")
             + f", and coordination was {100 * share:.0f}%" + ("" if priced else " of tokens") + ".",
             "# The limits below are those numbers rounded up; tighten them as you like.",
             "# tokensplit check exits 2 when a limit is exceeded.",
             "[budget]"]
    if priced:
        lines.append(f"day_usd = {_fmt(_round_up_money(per_day))}{'':<8}# average {_money(per_day)} a day")
    lines.append(f"max_coordination = {_round_up_share(share):.2f}  # last {days} days: {100 * share:.0f}%")
    rows = []
    for kind in ("room", "agent"):
        groups = []
        for k, g in (report.get("groups") or {}).items():
            if k.startswith(kind + ":"):
                name = k[len(kind) + 1:] if kind == "room" else _agent_parts(k)[0]
                groups.append((sum((g.get("cost") or {}).values()), sum((g.get("tokens") or {}).values()), name, g))
        merged = {}
        for cost, tokens, name, g in groups:  # an agent name in several rooms is one budget
            m = merged.setdefault(name.casefold(), [0.0, 0.0, name, {"cost": {}, "tokens": {}, "calls": 0}])
            m[0] += cost
            m[1] += tokens
            _add(m[3], g)
        for cost, tokens, name, g in sorted(merged.values(), key=lambda t: (-t[0], -t[1], t[2]))[:top]:
            if is_other(name):
                continue
            rows.append(f"# [budget.{kind}.{_key(name)}]")
            if priced:
                rows.append(f"# day_usd = {_fmt(_round_up_money(cost / days))}{'':<6}# average {_money(cost / days)} a day")
            s = _share(g, measure)
            rows.append(f"# max_coordination = {_round_up_share(s):.2f}  # last {days} days: {100 * s:.0f}%")
    if rows:
        lines += ["", "# Per room or agent: remove the # to use one (names as in the report; case does not matter)."]
        lines += rows
    return "\n".join(lines) + "\n"
