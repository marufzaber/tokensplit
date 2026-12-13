# How tokensplit measures

## The buckets

| Bucket | What counts |
|---|---|
| **Work** | Acting on the project: editing code, tests, builds, git, research, writing docs, showing results to a human (files, diffs, previews, terminal). |
| **Coordination** | Talking to or about the team: messages to agents, task board, looking up agents, reading other agents' chats, asks, setting reminders, spawning helpers, handoff briefs, and turns started by another agent that only reply. |
| **Coordination carry** | Coordination text still in the conversation, re-read as input on every later call while the agent works. |
| **Base overhead** | The system prompt, tool definitions and office instructions every call re-reads. |
| **Monitoring** | Checking usage limits or context; turns started by a reminder or the system that end with no work; Isomux's own background chat summaries (with `--scope all`). |
| **Stall** | Waiting in a loop (`sleep`, `until`, `while`, `Monitor`) and getting the same answer again. |
| **Waste** | Repeating a call when nothing changed since: the same call with the same or a failed result, a near-identical retry that fails the same way, re-reading an unchanged file or web page, or the same web search. |

## How it measures

1. **One model call is the unit.** Claude Code logs exact token counts for every call (input, cache reads,
   cache writes, output). Calls written twice in the log are counted once.
2. **Who started the turn.** Each turn begins with a message, and Isomux marks who sent it: a member,
   another agent, a reminder, a handoff, or the system. Messages from apps, webhooks and schedules count
   as system, not member.
3. **What the call did.** Its tool calls decide the label: an office API call such as `/api/tasks` or a
   message to an agent is coordination; editing files, git or web research is work. A command that does
   both counts half and half.
4. **What the call re-read.** On each later work call, the part of the input that is old coordination
   text counts as coordination carry.
5. **What it cost.** Tokens times list API prices from a dated price table (`tokensplit/prices.json`),
   per call.

All rules are deterministic: the same logs always give the same numbers. No AI model judges anything.

## Limitations

- **Rules, not understanding.** A single call that both answers a question and does work can be
  mislabeled. Waste only counts clear repeats, so it is a lower bound.
- **Measured accuracy.** On a blind review (by an AI agent) of real calls from one office (14 days),
  about 94% of calls got the bucket the reviewer gave them; work and coordination were right 95% of the
  time, monitoring 87.5% and calls split half/half as mixed 72.5%. See [docs/accuracy.md](accuracy.md).
- **Repeated office API polling is coordination**, not stall: checking the task board again and again
  counts as talking to the team.
- **Carry and base overhead are estimates.** Carry converts the coordination text still in the
  conversation into tokens, at a rate fitted per session (a default rate when a session is too short).
  After a context reset (compaction), older coordination text no longer counts. Base overhead uses each
  session's first call: its input minus the first prompt.
- **Dollars are list API prices**, from the date in `prices.json`. They match Claude Code's own cost for
  the same calls. Web search fees and Claude Code's helper calls are not in the transcripts. Claude Code
  writes a cost record now and then, covering the calls written before it (sub-agent calls included);
  when a session's latest record matches those calls, the difference is added as a separate "tool side
  costs" line, outside the percentages, as of that record. A record that does not match (a resumed
  session that restates earlier cost, or a run killed before writing one) leaves the session's side
  costs missing, and the report says for how many sessions. Models not in
  the price table (Claude, OpenAI and Gemini models are in it) count tokens but no dollars; add them with `--prices` (`tokensplit prices MODEL` writes a file to fill in).
  Isomux before v2026.12.8: its `/isomux-usage` shows higher lifetime dollars because it counts a
  resumed session's earlier cost again; its token totals match ours. For subscription users, dollars are what
  the same tokens would cost on the API, not what you pay.
- **Sessions it cannot match to an agent** (scripts, schedules, agents whose logs were deleted) are
  grouped as "Unmapped" under `--scope all`, and skipped under `--scope mine`. The data-quality box
  counts them.
- **Four sources** for now: an Isomux office, plain Claude Code, OpenAI Agents SDK traces and
  OpenTelemetry GenAI traces. From traces, base overhead, carry, waste and stall are not measured (they
  show as 0), and coordination counts only where the framework marks it. See
  [docs/sources.md](sources.md).
- **Scale.** Files are read one at a time and each one is reduced to sums at once, so memory stays
  flat: about 50 MB for the main process and under 100 MB per worker at 1 million calls. On a shared
  4-CPU machine, 1 million calls take 35–80 s, depending on the source and the load. See
  [tests/scale/README.md](../tests/scale/README.md). Traces cut over several files (as a rotating
  exporter does) are read again together: when every file cuts a trace, the report took about twice as long.
- **The transcript format is not a stable API.** Claude Code can change it without notice; tokensplit
  skips lines it cannot read.
- **It measures agent systems, not people.** Don't use it to judge the person who runs an agent.
