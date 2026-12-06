# SPDX-License-Identifier: Apache-2.0
"""Exact token and cost splits: dedupe, base overhead, carry, pricing."""
import glob, json, os

import pytest

from conftest import SESSIONS, TS as ts, records, session

OPUS = ts.PRICES["claude-opus-5-5"]


def all_session_names():
    out = []
    for f in sorted(glob.glob(os.path.join(SESSIONS, "*.jsonl")) + glob.glob(os.path.join(SESSIONS, "*", "subagents", "*.jsonl"))):
        out.append(os.path.relpath(f, SESSIONS)[:-6])
    return out


def raw_calls(name):
    """Assistant calls in the file, deduplicated by message id (last usage wins)."""
    calls = {}
    with open(session(name)) as fh:
        for line in fh:
            e = json.loads(line)
            if e["type"] == "assistant":
                calls[e["message"]["id"]] = e["message"]
    return list(calls.values())


@pytest.mark.parametrize("name", all_session_names())
def test_buckets_add_up_to_the_call(name):
    """Every record's buckets sum to the call's tokens and its priced cost."""
    rs, calls = records(name), raw_calls(name)
    assert len(rs) == len(calls)
    for r, m in zip(rs, calls):
        u = m["usage"]
        total = u["input_tokens"] + u["cache_read_input_tokens"] + u["cache_creation_input_tokens"] + u["output_tokens"]
        assert set(r["tokens"]) == set(ts.BUCKETS) == set(r["cost"])
        assert sum(r["tokens"].values()) == pytest.approx(total)
        assert sum(r["cost"].values()) == pytest.approx(ts.cost(m["model"], u) or 0.0)
        assert all(v >= 0 for v in list(r["tokens"].values()) + list(r["cost"].values()))


def test_same_message_id_counted_once():
    rs = records("s-dup-message-id")
    assert len(rs) == 2
    first = rs[0]
    # two transcript entries (text, then tool_use) share msg_dup_1: one call, latest usage
    assert sum(first["tokens"].values()) == 1000 + 100
    assert first["desc"].startswith("Edit:")
    assert first["label"] == "work"


def test_base_overhead_and_carry_exact():
    rs = records("s-carry-base")
    prompt1 = 400                                       # "[Sam] CANARY xxx..." is 400 chars
    base = 1000 - prompt1 // 4                          # first call input_all 1000
    assert rs[0]["tokens"]["base_overhead"] == base == 900
    assert rs[0]["tokens"]["coordination_carry"] == 0
    assert rs[0]["tokens"]["work"] == 1000 - base + 100

    # second call: started by an agent message, so that message is coordination context
    with open(session("s-carry-base")) as fh:
        agent_prompt = [json.loads(l) for l in fh][3]["message"]["content"]
    assert agent_prompt.startswith('"Worker A"')
    # carry = coordination characters in context x the session's tokens per character
    # (too few calls to calibrate here, so the default rate), capped at the input above base
    r = rs[1]
    assert r["trigger"] == "agent" and r["label"] == "work"
    rest = 2000 - base
    carry = min(rest, len(agent_prompt) * ts.carry.DEFAULT_TOKENS_PER_CHAR)
    share = carry / rest
    assert r["tokens"]["base_overhead"] == base
    assert r["tokens"]["coordination_carry"] == pytest.approx(carry)
    assert r["tokens"]["work"] == pytest.approx(rest - carry + 50)

    # cost: output goes to the label; input cost split by token share
    total = (100 * OPUS[0] + 50 * OPUS[1] + 1500 * OPUS[2] + 400 * OPUS[3]) / 1e6
    in_cost = total - 50 * OPUS[1] / 1e6
    assert r["cost"]["base_overhead"] == pytest.approx(in_cost * base / 2000)
    assert r["cost"]["coordination_carry"] == pytest.approx(in_cost * rest * share / 2000)
    assert r["cost"]["work"] == pytest.approx(total - in_cost * (base + rest * share) / 2000)

    # third call is smaller than the base (e.g. after compaction): base is clipped, and the
    # context reset dropped the agent message, so there is no carry
    assert rs[2]["tokens"]["base_overhead"] == 500
    assert rs[2]["tokens"]["coordination_carry"] == 0


def test_pricing():
    u = {"input_tokens": 1000, "output_tokens": 100}
    assert ts.cost("claude-opus-5-5", u) == pytest.approx((1000 * 4 + 100 * 20) / 1e6)
    assert ts.cost("claude-opus-5-5-20261101", u) == ts.cost("claude-opus-5-5", u)   # dated id
    assert ts.cost("gpt-unknown", u) is None
    assert ts.cost(None, u) is None
    # cache writes: split 5m / 1h when given, else all at the 5m price
    assert ts.cost("claude-opus-5-5", {"cache_creation_input_tokens": 3000,
                                       "cache_creation": {"ephemeral_5m_input_tokens": 1000,
                                                          "ephemeral_1h_input_tokens": 2000}}) == pytest.approx((1000 * 5 + 2000 * 8) / 1e6)
    assert ts.cost("claude-opus-5-5", {"cache_creation_input_tokens": 3000}) == pytest.approx(3000 * 5 / 1e6)
    assert ts.cost("claude-opus-5-5", {"cache_read_input_tokens": 1000}) == pytest.approx(1000 * 0.2 / 1e6)
    assert ts.cost("claude-opus-5-5", {"input_tokens": None}) == 0


def test_unpriced_model_keeps_tokens_but_no_cost():
    rs = records("s-pricing")
    assert [r["priced"] for r in rs] == [True, False, True]
    assert sum(rs[1]["cost"].values()) == 0
    assert sum(rs[1]["tokens"].values()) == 1100
