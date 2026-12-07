# SPDX-License-Identifier: Apache-2.0
"""#71: singular and plural counts in output text."""
from tokensplit.attribute import BUCKETS
from tokensplit.summary import summary_lines
from tokensplit.words import plural


def test_plural():
    assert plural(1, "model call") == "1 model call"
    assert plural(0, "model call") == "0 model calls"
    assert plural(1234, "session") == "1,234 sessions"
    assert plural(2, "match", "matches") == "2 matches"


def test_summary_says_1_model_call():
    g = {"cost": dict.fromkeys(BUCKETS, 0.0), "tokens": dict.fromkeys(BUCKETS, 0.0), "calls": 1}
    g["cost"]["work"], g["tokens"]["work"] = 1.0, 1620.0
    r = {"days": 7, "generated": "2026-12-07T00:00:00+00:00", "groups": {"office": g}, "pairs": {}, "quality": {}}
    assert "1 model call, " in summary_lines(r)[0]
