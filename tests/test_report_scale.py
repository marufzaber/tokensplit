# SPDX-License-Identifier: Apache-2.0
"""Report size at office scale (#23): the who-causes-whom rows in report.json are capped, and the
HTML tables show the top rows plus one "other (N ...)" row, so totals still add up."""
import io, json, random

import pytest

from tokensplit.attribute import BUCKETS
from tokensplit.findings import rule_top_senders
from tokensplit.pairs import cap_pairs, other_label
from tokensplit.report_html import amount, render_html


def group(c):
    cost = dict.fromkeys(BUCKETS, 0.0)
    cost["work"], cost["coordination"] = c * 0.6, c * 0.4
    return {"cost": cost, "tokens": {b: v * 1e5 for b, v in cost.items()}, "calls": 1}


def pair(c):
    return {"cost": c, "tokens": c * 1e5}


def office(n_agents, n_pairs, seed=1):
    rnd = random.Random(seed)
    groups = {"office": group(0.0)}
    names = [f"agent-{i:04d}" for i in range(n_agents)]
    for i, n in enumerate(names):
        c = rnd.random() + 0.01
        groups[f"agent:{n} | room-{i % 50}"] = group(c)
        groups.setdefault(f"room:room-{i % 50}", group(0.0))
        for key in ("office", f"room:room-{i % 50}"):
            for m in ("cost", "tokens"):
                for b in BUCKETS:
                    groups[key][m][b] += groups[f"agent:{n} | room-{i % 50}"][m][b]
    pairs = {}
    while len(pairs) < n_pairs:
        a, b = rnd.sample(names, 2)
        pairs[f"{a} -> {b}"] = pair(rnd.random())
    return {"generated": "2026-12-06T00:00:00+00:00", "days": 14, "prices": {}, "side_costs": {},
            "quality": {"calls": n_agents, "sessions_housekeeping": 0}, "groups": groups, "pairs": pairs}


def test_other_label():
    assert other_label(1) == "other (1 agent)"
    assert other_label(1234, "pair") == "other (1,234 pairs)"


def test_cap_pairs_keeps_small_offices_unchanged():
    pairs = {"A -> B": pair(1.0), "B -> A": pair(2.0), "A -> A": pair(0.5)}
    assert cap_pairs(pairs, keep=2) == pairs


def test_cap_pairs_folds_the_rest_per_sender():
    pairs = {"A -> B": pair(5.0), "A -> C": pair(1.0), "A -> D": pair(2.0),
             "B -> C": pair(4.0), "B -> D": pair(0.5), "C -> C": pair(0.1)}
    out = cap_pairs(pairs, keep=2)
    assert out == {"A -> B": pair(5.0), "B -> C": pair(4.0), "C -> C": pair(0.1),
                   "A -> other (2 agents)": {"cost": 3.0, "tokens": 3e5, "pairs": 2},
                   "B -> other (1 agent)": {"cost": 0.5, "tokens": 0.5e5, "pairs": 1}}
    # per-sender and office totals are exact
    assert sum(v["cost"] for v in out.values()) == pytest.approx(sum(v["cost"] for v in pairs.values()))


def test_top_sender_names_a_single_agent_over_a_folded_row():
    report = {"groups": {"office": group(100.0)},
              "pairs": {"A -> B": pair(2.0), "A -> other (9 agents)": {"cost": 5.0, "tokens": 5e5, "pairs": 9}}}
    f = rule_top_senders(report, 100.0)
    assert f["cost"] == 7.0
    assert f["evidence"]["senders"][0]["top_receiver"] == "B"


def test_html_tables_end_with_an_other_row():
    r = office(25, 15)
    for i, k in enumerate(sorted(k for k in r["groups"] if k.startswith("agent:"))):
        r["groups"][k] = group(100.0 - i)  # 100, 99, ... 76: the five left out sum to 390
    doc = render_html(r)
    assert "other (5 agents)" in doc and "other (5 rooms)" in doc  # 25 of each: 5 left after the top 20
    assert "other (5 pairs)" in doc
    assert amount(390.0, "cost") in doc.split("other (5 agents)")[1].split("</tr>")[0]
    # the top 20 are picked by spend: the cheapest five are not listed by name
    names = sorted(k[6:] for k in r["groups"] if k.startswith("agent:"))
    assert all(n in doc for n in names[:20]) and not any(n in doc for n in names[20:])


def test_small_tables_have_no_other_row():
    doc = render_html(office(5, 3))
    assert "other (" not in doc


def test_folded_pairs_count_as_their_pairs_in_the_html():
    r = office(30, 0)
    r["pairs"] = {f"agent-{i:04d} -> agent-{i + 1:04d}": pair(10.0 + i) for i in range(10)}
    r["pairs"]["agent-0000 -> other (7 agents)"] = {"cost": 1.0, "tokens": 1e5, "pairs": 7}
    r["pairs"]["agent-0001 -> agent-0000"] = pair(0.5)
    assert "other (8 pairs)" in render_html(r)


def test_1000_agents_stay_far_under_20_mb():
    r = office(1000, 20000)
    r["pairs"] = cap_pairs(r["pairs"])
    buf = io.StringIO()
    json.dump(r, buf, indent=1)
    assert len(buf.getvalue()) < 5_000_000
    doc = render_html(json.loads(buf.getvalue()))
    assert len(doc.encode()) < 100_000
    assert "other (980 agents)" in doc


def test_amounts_show_cents_under_100_dollars():
    # #76: whole dollars turned $0.26 into $0 and $1.68 into $2
    assert amount(0.26, "cost") == "$0.26" and amount(1.68, "cost") == "$1.68"
    assert amount(1234.5, "cost") == "$1,234"
    r = office(3, 0)
    r["pairs"] = {"agent-0001 -> agent-0000": pair(0.26)}
    assert "<td class=n>$0.26</td>" in render_html(r)
