# SPDX-License-Identifier: Apache-2.0
"""tokensplit: split an Isomux office's Claude Code spend into work vs coordination.

Buckets:

  work               acting on the project (code, tests, git, research, docs, apps)
  coordination       talking to the office: agent messages, task board, discovery,
                     reading other agents, asks, reminders, spawning, handoff briefs,
                     and reply-only turns triggered by another agent
  coordination_carry the share of a work call's input that is coordination content
                     still sitting in the conversation and being re-read
  base_overhead      system prompt, tool definitions and office instructions that
                     every call re-reads
  waste              a tool call that repeats an identical earlier call in the same
                     session and got the same result, or repeats one that failed
  stall              repeated identical polling (sleep/Monitor) with no new result
  monitoring         reminders, health checks and system wake-ups that end with no work

All rules are deterministic. Read-only on ~/.isomux.
"""


def _version():
    """The version from pyproject.toml, the only place it is written.

    A source checkout reads it from the pyproject.toml beside the package (so the code that runs
    reports its own version even if another copy is installed); an install reads its metadata.
    """
    import re
    from pathlib import Path
    try:
        text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        text = ""
    if re.search(r'^name = "tokensplit-cli"', text, re.M):
        m = re.search(r'^version = "([^"]+)"', text, re.M)
        if m:
            return m.group(1)
    try:
        from importlib.metadata import version
        return version("tokensplit-cli")
    except Exception:  # not installed and no pyproject.toml: e.g. a copied folder
        return "0+unknown"


__version__ = _version()
