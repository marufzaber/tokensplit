# SPDX-License-Identifier: Apache-2.0
"""Read input files in parallel (#23). Each file is read and summed on its own, in a worker
process when there are many files, and the per-file sums are merged in file order.

Only sums cross processes (groups, pairs, counters, side-cost sessions), never call records, so
memory stays bounded by the largest single file. Standard library only.
"""
import collections, copy, multiprocessing, os
from concurrent.futures import ProcessPoolExecutor

from . import attribute, codex, opencode, pricing

MIN_FILES = 32   # transcripts: below this many files, starting processes costs more than it saves
MIN_TRACE_FILES = 4  # trace files are usually few and large
MAX_JOBS = 8

_state = {}


def default_jobs():
    return max(1, min(MAX_JOBS, os.cpu_count() or 1))


def state():
    """What the current file job may read: overrides (its own copy), and the caller's extra values."""
    return _state


def _init(overrides, extra, prices):
    pricing.set_prices(prices)  # a spawned worker does not inherit --prices
    if overrides is not None:  # its own copy: each job reports its rule hits back
        overrides = copy.copy(overrides)
        overrides.hits = collections.Counter()
    _state.clear()
    _state.update(extra, overrides=overrides)


def _context():
    """Workers start from forkserver where it exists: this process may have threads running (the
    record receiver, a test's server), and fork() with threads can deadlock a worker, while the
    fork server is clean and single-threaded. Without forkserver: fork where it exists, else spawn
    (Windows)."""
    methods = multiprocessing.get_all_start_methods()
    for method in ("forkserver", "fork", "spawn"):
        if method in methods:
            return multiprocessing.get_context(method)
    return multiprocessing.get_context()


def map_files(fn, items, overrides=None, extra=None, n_jobs=None, min_items=None):
    """Yield fn(item) for each item, in order. fn is a module-level function that reads state().

    With n_jobs > 1 and at least min_items (default MIN_FILES) items, the items run in that many
    worker processes."""
    min_items = MIN_FILES if min_items is None else min_items
    n_jobs = default_jobs() if n_jobs is None else max(1, n_jobs)
    args = (overrides, extra or {}, pricing.active_prices())
    if n_jobs == 1 or len(items) < max(2, min_items):
        saved, prices = dict(_state), pricing.active_prices()
        try:
            _init(*args)
            for item in items:
                yield fn(item)
        finally:
            _state.clear()
            _state.update(saved)
            pricing.set_prices(prices)
        return
    with ProcessPoolExecutor(max_workers=n_jobs, initializer=_init, initargs=args, mp_context=_context()) as ex:
        yield from ex.map(fn, items, chunksize=max(1, len(items) // (n_jobs * 8)))


def _run(job):
    """Read one transcript file. job = (path, is_sub, sid, since_ms, until_ms, name, room, housekeeping,
    agent_rule, sender, subagent_start).

    sender is attribute.SENDER_FROM_PROMPT to take each turn's sender from its prompt (Isomux agent
    messages) through the `senders` map. Otherwise it is the agent that spawned the file (or None),
    and a turn started by another agent's message (a Claude Code teammate) names that agent instead.
    subagent_start is passed to attribute.parse_session (None: is_sub).
    Returns an Aggregator.partial()."""
    path, is_sub, sid, since_ms, until_ms, name, room, housekeeping, agent_rule, fixed_sender, sub_start = job
    ov = _state["overrides"]
    if ov is not None:
        ov.hits.clear()
    acc = attribute.Aggregator(ov)
    senders = _state["senders"]
    totals, entries = acc.session_totals(sid), None
    if opencode.is_job(path):  # an OpenCode session, read from its database in Claude Code's shape
        entries, stats = opencode.entries(path)
        totals = None
        for k, v in stats.items():
            acc.quality[k] += v
    elif codex.is_rollout(path):  # a Codex rollout, read in Claude Code's shape; it has no cost record
        entries, stats = codex.entries(path)
        totals = None
        for k, v in stats.items():
            if k == "web_search_ms":
                inside = sum(1 for t in v if t >= since_ms and (until_ms is None or t < until_ms))
                if inside:
                    acc.quality["codex_web_search_calls"] += inside
            else:
                acc.quality[k] += v
    for rec in attribute.parse_session(path, since_ms, is_sub, ov, until_ms, totals,
                                       prompt_classifier=_state["classifier"], subagent_start=sub_start,
                                       entries=entries):
        acc.add(rec, name, room, housekeeping=housekeeping, agent_rule=agent_rule,
                sender=attribute.turn_sender(rec, name, fixed_sender, senders))
    return acc.partial()


def run(acc, jobs, senders=None, classifier=None, n_jobs=None):
    """Merge every transcript job's sums into `acc` (an Aggregator), in job order.

    `senders` maps a sender id in a prompt to the name the report uses; `classifier` decides who
    started a turn (attribute.parse_session's prompt_classifier)."""
    for p in map_files(_run, jobs, acc.overrides, {"senders": senders or {}, "classifier": classifier}, n_jobs):
        acc.merge(p)
    return acc
