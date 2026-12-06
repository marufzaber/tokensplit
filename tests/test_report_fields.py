# SPDX-License-Identifier: Apache-2.0
"""report.json fields for the data-quality box (#5) and stall findings (#4). Synthetic data only."""
import json
import os
from datetime import datetime, timezone

import pytest

from tokensplit import attribute
from tokensplit.attribute import safe_model, tool_what

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def bash(cmd):
    return {"name": "Bash", "input": {"command": cmd}}


@pytest.mark.parametrize("block, what", [
    (bash("gh pr list --state open"), "Bash: gh"),
    (bash("sleep 60; gh run list"), "Bash: gh"),
    (bash("until [ -f x ]; do sleep 5; done"), "Bash: other"),
    (bash("cd /repo && FOO=1 /usr/bin/git status"), "Bash: git"),
    (bash("timeout 30 curl -s -H 'Authorization: Bearer SECRET' localhost:4000/api/x"), "Bash: curl"),
    (bash(""), "Bash"),
    (bash("$(cat cmd.txt)"), "Bash: other"),
    (bash("sk-ant-api03-abc --x"), "Bash: other"),         # #42: an odd first word never gets through
    (bash('"$HOME/bin/deploy" now'), "Bash: other"),
    (bash("./mytool --flag"), "Bash: other"),
    (bash("python3 -m pytest"), "Bash: python3"),
    ({"name": "Monitor", "input": {"anything": "here"}}, "Monitor"),
    ({"name": "mcp__github__list prs", "input": {}}, "tool"),
])
def test_tool_what_never_holds_arguments(block, what):
    assert tool_what(block) == what


def test_safe_model():
    assert safe_model("claude-opus-5-5") == "claude-opus-5-5"
    assert safe_model("<synthetic>") == "<synthetic>"
    assert safe_model("a model with spaces") == "other"
    assert safe_model(None) == "other"
    assert safe_model("x" * 65) == "other"


def _call(mid, model, usage, ts="2026-12-04T10:00:00Z"):
    return {"type": "assistant", "timestamp": ts, "uuid": mid,
            "message": {"id": mid, "model": model, "usage": usage, "content": [{"type": "text", "text": "ok"}]}}


def test_zero_token_synthetic_calls_are_not_unpriced(tmp_path):
    proj = tmp_path / ".isomux/provider-homes/p1/claude/projects/-home-x"
    proj.mkdir(parents=True)
    (tmp_path / ".isomux/logs").mkdir()
    lines = [{"type": "user", "message": {"role": "user", "content": "hello"}},
             _call("m1", "<synthetic>", {"input_tokens": 0, "output_tokens": 0}),
             _call("m2", "claude-unknown-9", {"input_tokens": 100, "output_tokens": 10}),
             _call("m3", "claude-opus-5-5", {"input_tokens": 100, "output_tokens": 10})]
    f = proj / "s-1.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    os.utime(f, (NOW.timestamp(), NOW.timestamp()))
    r = attribute.build_report(days=14, home=str(tmp_path), agents={}, now=NOW)
    q = r["quality"]
    assert q["calls"] == 3
    assert q["calls_unpriced"] == 1
    assert q["unpriced_models"] == {"claude-unknown-9": 1}
    assert q["sessions_housekeeping"] == 0
    assert "stall_clusters" not in r
