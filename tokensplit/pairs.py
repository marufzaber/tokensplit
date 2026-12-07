# SPDX-License-Identifier: Apache-2.0
"""Who-causes-whom rows: keep report.json small at any office size (#23).

A pair is "<sender> -> <receiver>": spend in turns started by a message from sender to receiver.
An office of n agents can have up to n * (n - 1) pairs. The biggest PAIRS_MAX pairs between two
agents are kept as they are. Each sender's remaining pairs become one row
"<sender> -> other (N agents)" with "pairs": N, so per-sender and office totals stay exact.
Pairs of an agent with itself are always kept (at most one per agent).
"""

from .words import plural

PAIRS_MAX = 2000
OTHER_PREFIX = "other ("


def other_label(n, noun="agent"):
    return f"other ({plural(n, noun)})"


def is_other(name):
    return name.startswith(OTHER_PREFIX)


def cap_pairs(pairs, keep=None):
    """Return pairs with all but the `keep` (default PAIRS_MAX) biggest cross-agent pairs folded per sender."""
    keep = PAIRS_MAX if keep is None else keep
    cross = []
    out = {}
    for k, v in pairs.items():
        sender, _, receiver = k.partition(" -> ")
        if sender == receiver:
            out[k] = dict(v)
        else:
            cross.append((k, sender, v))
    if len(cross) <= keep:
        out.update((k, dict(v)) for k, _, v in cross)
        return out
    cross.sort(key=lambda t: (-t[2]["cost"], -t[2]["tokens"], t[0]))
    out.update((k, dict(v)) for k, _, v in cross[:keep])
    rest = {}
    for _, sender, v in cross[keep:]:
        r = rest.setdefault(sender, {"cost": 0.0, "tokens": 0.0, "pairs": 0})
        r["cost"] += v["cost"]
        r["tokens"] += v["tokens"]
        r["pairs"] += 1
    for sender, r in rest.items():
        out[f"{sender} -> {other_label(r['pairs'])}"] = r
    return out
