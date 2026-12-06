# SPDX-License-Identifier: Apache-2.0
"""Coordination carry in tokens: calibrate characters to tokens per session.

Between two consecutive model calls of a session, the input grows by the tokens of everything added
to the conversation in between (tool results, prompts, the previous call's text and tool calls),
plus a roughly fixed amount per call (tool-call framing, reminders the harness adds, thinking that
is sent back). So per session, over those intervals:

    input growth (tokens) ~= overhead + tokens_per_char * characters added

A least-squares fit gives `tokens_per_char`. A call's carry is then the coordination characters
still in its context times that rate, capped at the call's input above the base overhead.

Context resets: when a call's input is less than half the previous call's (compaction, /clear),
only what was added since the previous call is still in context; earlier coordination text is gone.
That interval is not used for the fit.
"""

# Used when a session has too few usable intervals, or the fit is implausible. The median of
# per-session fits on an Isomux office in December 2026 (Claude Opus 5.5 / Sonnet 5.5 tokenizer).
DEFAULT_TOKENS_PER_CHAR = 0.44
MIN_INTERVALS = 10
PLAUSIBLE = (0.15, 1.2)       # tokens per character: outside this, the fit is not trusted
INTERVAL_RATIO = (0.05, 5.0)  # an interval's tokens/char outside this (images, base64) is skipped


def is_reset(prev_input, input_all):
    """A call whose input fell to under half the previous call's: the context was reset."""
    return bool(prev_input) and 0 < input_all < prev_input / 2


def fit_tokens_per_char(intervals):
    """(tokens_per_char, calibrated) from (characters added, input growth in tokens) pairs."""
    pts = [(dc, dt) for dc, dt in intervals
           if dc > 0 and dt > 0 and INTERVAL_RATIO[0] <= dt / dc <= INTERVAL_RATIO[1]]
    if len(pts) < MIN_INTERVALS:
        return DEFAULT_TOKENS_PER_CHAR, False
    n = len(pts)
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    if not sxx:
        return DEFAULT_TOKENS_PER_CHAR, False
    slope = sum((x - mx) * (y - my) for x, y in pts) / sxx
    if not PLAUSIBLE[0] <= slope <= PLAUSIBLE[1]:
        return DEFAULT_TOKENS_PER_CHAR, False
    return slope, True
