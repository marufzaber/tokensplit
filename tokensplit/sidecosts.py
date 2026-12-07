# SPDX-License-Identifier: Apache-2.0
"""Tool side costs (#3): spend that Claude Code records but the transcript has no message for.

Claude Code keeps a running cost record per session, the `cost-state` line in the transcript
(`totalCostUSD`, and per model `modelUsage` with token counts and `webSearchRequests`). Besides
the calls in the transcript it includes web search fees and helper calls (mostly Claude Haiku
processing WebFetch / WebSearch results). Per session:

    side cost = Claude Code's total - the transcript's calls at built-in (Claude Code's) prices

This is used only when the record covers every call in the transcript: for every model, its
cache-read tokens match the transcript's within 1%. A run that ended without writing the record
(a killed process) leaves it incomplete; such sessions are counted as unverified instead.

The record has no timestamps, so a session's side cost is spread over the report window in
proportion to the session's transcript cost inside the window. It cannot be tied to single calls,
so the report shows it as its own line, in the total dollars but outside the bucket percentages.
"""
import collections

COVERAGE = 0.01  # cache-read tokens may differ by this share before a record counts as incomplete


def last_cost_state(entries):
    """The latest cost record in a transcript, or None."""
    st = None
    for e in entries:
        if e.get("type") == "cost-state":
            st = e
    return st


class Session:
    """What one session (main transcript plus its sub-agent files) adds up to."""

    def __init__(self):
        self.visible = 0.0        # transcript calls at built-in prices, whole session
        self.in_window = 0.0      # the same, only calls inside the report window
        self.cache_read = collections.Counter()  # model -> transcript cache-read tokens
        self.state = None         # the main transcript's cost record

    def merge(self, other):
        """Add another part of the same session (a sub-agent file read elsewhere)."""
        self.visible += other.visible
        self.in_window += other.in_window
        self.cache_read.update(other.cache_read)
        self.state = self.state or other.state

    def add_call(self, model, usage, builtin_cost, in_window):
        self.visible += builtin_cost
        if in_window:
            self.in_window += builtin_cost
        if model and model != "<synthetic>":
            self.cache_read[model] += usage.get("cache_read_input_tokens", 0) or 0

    def covered(self):
        mu = (self.state or {}).get("modelUsage") or {}
        for model, cr in self.cache_read.items():
            got = (mu.get(model) or {}).get("cacheReadInputTokens", 0) or 0
            if abs(got - cr) > COVERAGE * max(cr, 1):
                return False
        return True

    def side(self, web_search_per_1k):
        """(side cost, of which web search fees) inside the window, or None when unverified."""
        if not self.state or not self.covered():
            return None
        total = self.state.get("totalCostUSD") or 0.0
        searches = sum((m or {}).get("webSearchRequests", 0) or 0 for m in (self.state.get("modelUsage") or {}).values())
        side = max(0.0, total - self.visible)
        share = self.in_window / self.visible if self.visible else 0.0
        web = min(side, searches * web_search_per_1k / 1000)
        return side * share, web * share


def summarize(sessions, web_search_per_1k):
    """The report's "side_costs" block from {session id: Session}. Only sessions with calls in the
    window count."""
    out = {"cost": 0.0, "web_search": 0.0, "helper_calls": 0.0, "sessions": 0, "sessions_unverified": 0}
    for s in sessions.values():
        if not s.in_window:
            continue
        r = s.side(web_search_per_1k)
        if r is None:
            out["sessions_unverified"] += 1
            continue
        out["sessions"] += 1
        out["cost"] += r[0]
        out["web_search"] += r[1]
    out["helper_calls"] = out["cost"] - out["web_search"]
    return out
