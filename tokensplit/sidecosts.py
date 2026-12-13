# SPDX-License-Identifier: Apache-2.0
"""Tool side costs (#3): spend that Claude Code records but the transcript has no message for.

Claude Code keeps a running cost record per session, the `cost-state` line in the transcript
(`totalCostUSD`, and per model `modelUsage` with token counts and `webSearchRequests`). Besides
the calls in the transcript it includes web search fees and helper calls (mostly Claude Haiku
processing WebFetch / WebSearch results). Per session:

    side cost = Claude Code's total - the transcript's calls at built-in (Claude Code's) prices

Claude Code writes the record only now and then, and each one covers exactly the calls written
before it: the main transcript's calls before the record, plus the sub-agent calls that ran before
the main transcript's last entry ahead of it. A session's latest record is compared with those calls
(#101): for every model, the record's cache-read tokens must match theirs within 1%. A record that
does not match (a resumed session whose record restates earlier cost, or a run that ended without
writing one) leaves the session unverified, and it adds nothing. Calls after the latest record are
not covered yet: side costs are as of each session's latest record.

The record has no timestamps, so a session's side cost is spread over the report window in
proportion to the covered calls' transcript cost inside the window. It cannot be tied to single
calls, so the report shows it as its own line, in the total dollars but outside the bucket
percentages.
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
        self.in_window = 0.0      # transcript calls at built-in prices inside the window (covered or not)
        self.visible = 0.0        # main-file calls the record covers, at built-in prices
        self.visible_in_window = 0.0
        self.cache_read = collections.Counter()  # model -> cache-read tokens of those calls
        self.sub_calls = []       # (ts ms, model, cache-read tokens, built-in cost, in window) of sub-agent files
        self.state = None         # the main transcript's latest cost record
        self.cover_ts = None      # ms of the main transcript's last entry before that record

    def merge(self, other):
        """Add another part of the same session (a sub-agent file read elsewhere)."""
        self.in_window += other.in_window
        self.visible += other.visible
        self.visible_in_window += other.visible_in_window
        self.cache_read.update(other.cache_read)
        self.sub_calls += other.sub_calls
        if self.state is None:
            self.state, self.cover_ts = other.state, other.cover_ts

    def set_state(self, state, cover_ts):
        self.state, self.cover_ts = state, cover_ts

    def add_call(self, model, usage, builtin_cost, in_window, covered=True):
        """A main-file call; `covered`: it came before the latest cost record."""
        if in_window:
            self.in_window += builtin_cost
        if covered:
            self.visible += builtin_cost
            if in_window:
                self.visible_in_window += builtin_cost
            if model and model != "<synthetic>":
                self.cache_read[model] += usage.get("cache_read_input_tokens", 0) or 0

    def add_sub_call(self, ts, model, usage, builtin_cost, in_window):
        """A sub-agent call: covered when it ran before the main file's last entry ahead of the record."""
        if in_window:
            self.in_window += builtin_cost
        cr = (usage.get("cache_read_input_tokens", 0) or 0) if model and model != "<synthetic>" else 0
        self.sub_calls.append((ts, model, cr, builtin_cost, in_window))

    def _covered_totals(self):
        """(cost, cost in window, cache reads per model) of every call the latest record covers."""
        visible, in_window, cache_read = self.visible, self.visible_in_window, collections.Counter(self.cache_read)
        for ts, model, cr, c, inw in self.sub_calls:
            if self.cover_ts is not None and ts <= self.cover_ts:
                visible += c
                in_window += c if inw else 0.0
                if model and model != "<synthetic>":
                    cache_read[model] += cr
        return visible, in_window, cache_read

    def covered(self):
        mu = (self.state or {}).get("modelUsage") or {}
        for model, cr in self._covered_totals()[2].items():
            got = (mu.get(model) or {}).get("cacheReadInputTokens", 0) or 0
            if abs(got - cr) > COVERAGE * max(cr, 1):
                return False
        return True

    def rate(self, web_search_per_1k):
        """(side cost, of which web search fees) per dollar of the calls the record covers, or None when
        unverified: `tokensplit watch` gives each covered call its share."""
        if not self.state or not self.covered():
            return None
        visible = self._covered_totals()[0]
        if not visible:
            return 0.0, 0.0
        total = self.state.get("totalCostUSD") or 0.0
        searches = sum((m or {}).get("webSearchRequests", 0) or 0 for m in (self.state.get("modelUsage") or {}).values())
        side = max(0.0, total - visible)
        return side / visible, min(side, searches * web_search_per_1k / 1000) / visible

    def side(self, web_search_per_1k):
        """(side cost, of which web search fees) inside the window, or None when unverified."""
        if not self.state or not self.covered():
            return None
        visible, in_window, _ = self._covered_totals()
        total = self.state.get("totalCostUSD") or 0.0
        searches = sum((m or {}).get("webSearchRequests", 0) or 0 for m in (self.state.get("modelUsage") or {}).values())
        side = max(0.0, total - visible)
        share = in_window / visible if visible else 0.0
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
