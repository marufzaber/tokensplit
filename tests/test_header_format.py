# SPDX-License-Identifier: Apache-2.0
"""#2 and #12: the HTML header and the chat summary format numbers the same way; legend and wording."""
import json, os, re, sys
from datetime import datetime, timezone

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tokensplit import attribute, report_html, summary  # noqa: E402


def fixture_report():
    r = attribute.build_report(days=14, home=os.path.join(HERE, "fixtures", "home"), agents={},
                               now=datetime(2026, 12, 5, tzinfo=timezone.utc))
    return json.loads(json.dumps(r, default=list))


@pytest.mark.parametrize("t, text", [(0, "0"), (4_400, "4,400"), (99_999, "99,999"), (100_000, "0.1M"),
                                     (3_189_300, "3.2M"), (9_949_999, "9.9M"), (10_000_000, "10M"),
                                     (1_240_400_000, "1,240M")])
def test_tokens_format(t, text):
    assert summary._tokens(t) == text


def test_header_matches_summary():
    r = fixture_report()
    sub = re.search(r"<div class=sub>(.*?)</div>", report_html.render_html(r)).group(1)
    line = summary.summary_lines(r)[0]
    tokens = re.search(r"([\d.,]+M?) tokens", line).group(1)
    money = re.search(r"(\$[\d.,]+) at list API prices", line).group(1)
    assert f"· {tokens} tokens ·" in sub
    assert f"≈{money} at list API prices" in sub
    assert "0M tokens" not in sub and "0.0M" not in line


def test_legend_and_wording():
    doc = report_html.render_html(fixture_report())
    assert "Waste (repeats with nothing changed)" in doc and "identical retries" not in doc
    assert "agents talking to each other" in doc and "talking to the office" not in doc
    assert "talking to each other" in summary.summary_lines(fixture_report())[1]
