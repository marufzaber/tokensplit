# SPDX-License-Identifier: Apache-2.0
"""Carry in tokens (#8): per-session characters-to-tokens calibration and context resets."""
import json

import pytest

from conftest import TS as ts

C = ts.carry


def test_fit_recovers_rate_and_ignores_overhead():
    pts = [(dc, 300 + 0.5 * dc) for dc in range(100, 2100, 100)]  # 20 intervals, 300 tokens overhead
    rate, ok = C.fit_tokens_per_char(pts)
    assert ok and rate == pytest.approx(0.5)


def test_fit_skips_image_like_intervals():
    pts = [(dc, 300 + 0.5 * dc) for dc in range(100, 2100, 100)]
    pts += [(500_000, 1600), (800_000, 1700)]  # base64 images: many characters, few tokens
    assert C.fit_tokens_per_char(pts)[0] == pytest.approx(0.5)


@pytest.mark.parametrize("pts", [
    [(100, 50)] * 5,                                    # too few intervals
    [(100, 50)] * 20,                                   # no spread in characters
    [(dc, 3 * dc) for dc in range(100, 2100, 100)],     # 3 tokens per character: implausible
    [(dc, -5) for dc in range(100, 2100, 100)],         # input shrank: not usable
])
def test_fit_falls_back_to_the_default(pts):
    assert C.fit_tokens_per_char(pts) == (C.DEFAULT_TOKENS_PER_CHAR, False)


def test_is_reset():
    assert C.is_reset(10_000, 4_000)
    assert not C.is_reset(10_000, 6_000)
    assert not C.is_reset(None, 10)
    assert not C.is_reset(10_000, 0)  # no usage: says nothing


def _session(tmp_path, n=12, reset=False):
    """An agent message (coordination, 1,000 chars), then n work calls whose input grows by exactly
    300 + 0.5 per character of each tool result; optionally a compaction-like reset at the end."""
    lines, inp = [], 5000
    lines.append({"type": "user", "message": {"role": "user",
                  "content": '"Lead" (agent id: agent-1-a, same manager) from Room "R" ' + "x" * 943}})
    for i in range(n):
        tid = f"t{i}"
        cmd = {"command": f"ls {i:03d}"}
        lines.append({"type": "assistant", "timestamp": f"2026-12-01T10:{i:02d}:00Z",
                      "message": {"id": f"m{i}", "model": "claude-opus-5-5",
                                  "usage": {"input_tokens": inp, "output_tokens": 10},
                                  "content": [{"type": "tool_use", "id": tid, "name": "Bash", "input": cmd}]}})
        result = "r" * (200 + 100 * i)
        lines.append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": result}]}})
        inp += 300 + 0.5 * (len(result) + len(json.dumps(cmd)))
    if reset:
        lines.append({"type": "user", "message": {"role": "user", "content": "[Sam] continue from the summary"}})
        lines.append({"type": "assistant", "timestamp": "2026-12-01T11:00:00Z",
                      "message": {"id": "mr", "model": "claude-opus-5-5",
                                  "usage": {"input_tokens": 6000, "output_tokens": 10},
                                  "content": [{"type": "text", "text": "ok"}]}})
    f = tmp_path / "s.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return list(ts.parse_session(str(f), 0))


def test_carry_uses_the_session_rate(tmp_path):
    rs = _session(tmp_path)
    agent_chars = len('"Lead" (agent id: agent-1-a, same manager) from Room "R" ') + 943
    assert agent_chars == 1000
    assert rs[0]["tokens"]["coordination_carry"] == 250   # capped: base is 5000 - 1000 // 4
    for r in rs[1:]:
        assert r["tokens"]["coordination_carry"] == pytest.approx(agent_chars * 0.5)


def test_reset_drops_earlier_coordination(tmp_path):
    rs = _session(tmp_path, reset=True)
    assert rs[-2]["tokens"]["coordination_carry"] > 0
    assert rs[-1]["tokens"]["coordination_carry"] == 0


def test_carry_is_capped_at_the_input_above_base(tmp_path):
    rs = _session(tmp_path, n=3)  # default rate; the first call's base leaves little input
    for r in rs:
        rest = sum(r["tokens"].values()) - r["tokens"]["base_overhead"] - 10
        assert r["tokens"]["coordination_carry"] <= rest + 1e-9
