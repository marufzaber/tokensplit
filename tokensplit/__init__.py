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
__version__ = "0.1.0"
