# tokensplit

**How much of your agent team's spend is real work, and how much is agents talking to each other?**

`tokensplit` reads the logs your AI agents already write. It splits every token, and what it would cost
at API prices, into **work**, **coordination** and a few kinds of overhead. Coordination covers messages
between agents, task-board traffic, handoffs, status updates, and the hidden cost of re-reading all of
that on every later call. You see the split per team, per agent, and which agent's messages caused which
agent's spend.

> **Status: v0.1.** It works on an [Isomux](https://github.com/nmamano/isomux) office whose agents run
> Claude Code, on plain Claude Code sessions, and on OpenAI Agents SDK and OpenTelemetry traces (fewer
> buckets are measured from traces). Numbers are estimates from fixed rules; see
> [How it measures](#how-it-measures) and [Limitations](#limitations).

## Why

Multi-agent setups multiply cost. Much of that growth is not extra work: it is coordination. Agents brief
each other, ask for status, review, hand off, and every message stays in the conversation and gets
re-read on every later call.

Today's tools show **how much** each agent or run spent. None we found shows **what it was spent on**
in these terms. We checked about 100 open-source tools, commercial observability products, papers and
agent orchestrators (December 2026). The closest are listed under [Related work](#related-work).

## What you get

An HTML report. The first screen fits without scrolling. Illustrative, with made-up numbers and names:

```
Where your office's tokens went
Last 14 days · 8,150 model calls · 1,240M tokens · ≈$1,925 total, of which ≈$95.00 tool side
costs (web search fees and helper calls, priced by Claude Code; not in the percentages)

28% of spend was coordination: 19% agents talking to each other,
plus 9% re-reading that talk while working. 56% was real work.

[■■■■■■■■■■■■■■■■■■■■■■■■■■■■■■■■■■□□□□□□□□□□□□□□□□□▒▒▒▒▒░░░░░]
 Work 56%  Coordination 19%  Coordination carry 9%  Base overhead 8%
 Monitoring 4%  Stall 2%  Waste 2%

Data quality: 98%   (sessions read, sessions not matched to an agent, calls with no price, ...)

Top findings
1. Lead Bot spent 71% of its $412 on coordination, the highest among agents with at least
   2% of spend (office average 28%).
2. 46% of all spend ($842) happened in turns started by another agent's message, not by a human.
3. Worker B (Dev) repeated the same CI check 9 times with no new result ($21).
```

- **Findings** come from fixed rules: the most coordination-heavy agents, spend started by other agents,
  who sent the messages that caused the most spend, repeated polling, and agents that pay more to re-read
  old coordination than to coordinate.
- **Data quality** says how much of the data the report could use: sessions not matched to an agent,
  agents with no known room, calls with no price, and sessions skipped by `--scope`. Each line that needs
  attention says how to fix it.
- Below that, collapsed sections: per room, per agent, **who causes whom** (spend in agent B started by
  agent A's messages), and how it was measured. Each table shows the biggest rows and one "other (N agents)"
  row for the rest, so it adds up at any office size. `report.json` keeps every room and agent and the 2,000
  biggest pairs; each sender's smaller pairs become one "other (N agents)" row.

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

## Quick start (Isomux office)

Run it as an agent inside the office, or anywhere `ISOMUX_AGENT_TOKEN` and `~/.isomux` are available.
Python 3.10+, no runtime dependencies.

```bash
pipx install git+https://github.com/marufzaber/tokensplit   # installs the `tokensplit` command
tokensplit demo                                             # sample report from made-up agents, no office needed
tokensplit doctor                                           # checks your data, says what is missing and how to fix it
tokensplit report --days 14 --out report.html --json report.json
tokensplit summary report.json                              # five lines for chat
```

`pip install git+https://github.com/marufzaber/tokensplit` works too. tokensplit is not on PyPI yet;
when it is, the package will be `tokensplit-cli` (the command stays `tokensplit`).
Without installing: `python3 -m tokensplit report ...` from the root of a clone.

Not an Isomux office? Plain Claude Code, the OpenAI Agents SDK and OpenTelemetry traces work too:
[Getting your data into tokensplit](docs/sources.md) has a short recipe for each.

| Option | What it does |
|---|---|
| `--days N` | Look back N days (default 14). |
| `--since`, `--until` | A fixed window: `YYYY-MM-DD` or an ISO time, UTC unless a zone is given. A bare `--until` date includes that whole day. |
| `--scope mine` | Default. Only the agents the office API shows for your token. See [Scope](#scope). |
| `--scope all` | Every transcript on the machine. For office owners. |
| `--config FILE`, `--no-config` | Your own labeling rules. See [Overrides](#overrides). |
| `--prices FILE` | Your own prices, laid over the built-in table. |
| `--claude-code [DIR]` | Read plain Claude Code sessions instead of the office (DIR defaults to `~/.claude`). See [Plain Claude Code](#plain-claude-code-no-isomux). |
| `--openai-agents PATH` | Read OpenAI Agents SDK trace exports instead of the office. See [OpenAI Agents SDK traces](#openai-agents-sdk-traces). |
| `--otel PATH` | Read OpenTelemetry traces instead of the office. See [OpenTelemetry traces](#opentelemetry-traces-outside-isomux). |

Other commands:

```bash
tokensplit compare before.json after.json        # what changed between two reports
tokensplit render report.json report.html        # re-render a saved report
tokensplit demo --out demo.html                  # a synthetic week of made-up agents, every bucket
```

`compare` shows each bucket's share and dollars in both reports, and which findings appeared, went
away or stayed.

### What it reads and writes

It **only reads**: files under `~/.isomux`, the agent list from the local office API, a
`tokensplit.toml`/`.json` in the working directory or given with `--config`, and a `--prices` file. It never
writes under `~/.isomux`, and it makes no network calls except to the local Isomux API at
`localhost:4000`. With `--claude-code` it reads only `~/.claude/projects` (or the folder you give); with
`--otel` or `--openai-agents`, only the trace files you name. Those three never call the office API.
Config and price files are read the same way for every source.

The report contains numbers, agent names and room names, never conversation text. It names your agents
and rooms, so share it with care.

## Plain Claude Code (no Isomux)

    tokensplit report --claude-code [DIR] --days 14 --out report.html     # DIR defaults to ~/.claude

Reads `~/.claude/projects`: each project is a room, the top-level session is `main`, and each sub-agent
is named by its type (`Explore`, `general-purpose`, or your custom agent's name; never its free-text
description). "Who causes whom" is the spend of each sub-agent charged to the session or sub-agent that
spawned it. A plain prompt counts as the human; prompts Claude Code injects itself (command output,
task notifications, interruptions, compaction summaries) count as system. `--scope` does not apply.
Project directory names appear in the report as rooms and can be private (an unreleased product's
name, a client's name): share the report only with people who may see them.

Agent teams (in-process teammates) are read too: a teammate is named by the name the lead gave it,
and "who causes whom" follows each message: a teammate's turn is charged to the teammate or lead
(`main`) whose message started it.

## Scope

By default (`--scope mine`) the report covers only the agents the office API returns for your token:
live agents in your manager's rooms and the agents your manager spawned and later removed. Every other
transcript on the machine (other members' agents, sessions with no known agent, Isomux's own chat
summaries) is skipped without being read, and the data-quality box says how many. Without a working
office API, `--scope mine` stops with an error instead of reading everything.

`--scope all` reads every transcript on the machine. It is meant for office owners.

## /tokensplit in an Isomux office

`skills/tokensplit/SKILL.md` is a skill. In any agent's chat, `/tokensplit` runs the report for the last
7 days, posts a five-line summary and attaches the HTML. `/tokensplit 14` sets the number of days;
`/tokensplit --since 2026-11-01 --until 2026-11-30` sets a window.

To install it, run `tokensplit install-skill`. It writes `~/.claude/skills/tokensplit/SKILL.md`; use
`--dir` for another skills folder (in an Isomux office, the Skills page shows where), and `--force` to
replace a copy you edited. Or create a `tokensplit` skill there with the same text. The skill needs `tokensplit`
on the PATH, or `TOKENSPLIT_HOME` set to a clone of this repo. Reports go to `~/tokensplit-reports/`.

## OpenTelemetry traces (outside Isomux)

    tokensplit report --otel traces.jsonl --out report.html --json report.json

`--otel` reads OTLP/JSON trace files (a file or a folder; repeatable) that follow the OpenTelemetry GenAI semantic
conventions, instead of this Isomux office. It never calls the office API or reads `~/.isomux`.
- Model calls are the inference spans (`chat`, `generate_content`, …); tokens come only from those, so agent
  spans that repeat the same usage are not double-counted.
- The agent is the nearest `invoke_agent` span; the room is the nearest workflow/runner span, else `service.name`.
- Coordination is counted only where the framework marks it: tools with `gen_ai.transfer.*` attributes or that invoke
  another agent, and `plan` spans. Those hand-offs also drive "who causes whom".
- Base overhead, carry, waste and stall are not measured from traces (they show as 0).
- Without `--days/--since/--until`, every span in the files counts; `--until` alone means the 14 days before it.
  `--prices` applies as for an office report.

## OpenAI Agents SDK traces

    tokensplit report --openai-agents agent-traces.jsonl --out report.html

Reads the OpenAI Agents SDK's own trace export (JSON lines of `Trace.export()` / `Span.export()`). To produce it, add
the processor in `examples/openai_agents_jsonl.py` to your app (`add_trace_processor(JsonlTraceFile("agent-traces.jsonl"))`);
it writes only names, models, token usage and hand-offs, never prompts, outputs or tool arguments.
The SDK's spans map onto the OpenTelemetry rules above: `agent` → agent, `generation`/`response` → model calls,
`function` → tools, `handoff` → a hand-off (coordination, and "who causes whom" for the agent it hands to).
`response` spans carry no model name, so those calls are counted but unpriced.
When no call in a report has a price (for example only `gpt-*` models), the HTML, `summary` and `compare` show
shares of tokens instead of dollars and say so; `--prices` adds dollar prices for any model.

## Overrides

Put a `tokensplit.toml` (Python 3.11+) or `tokensplit.json` in the working directory, or pass
`--config FILE`. Your rules win over the built-in ones, and the report shows "N overrides applied" with
a match count per rule (matches are tool calls for routes and tools, and model calls for agents).
`--no-config` skips the file.

    [routes]                              # office API path prefix, or host:port/path
    "/api/tasks" = "work"                 # work | coordination | monitoring
    "localhost:8080/api/sync" = "coordination"

    [tools]                               # tool name or glob
    "mcp__slack__*" = "coordination"      # work | coordination | monitoring | neutral

    [agents]                              # agent name or id: all its spend goes to one bucket
    "Lead Bot" = "coordination"

The JSON form has the same structure: `{"routes": {"/api/tasks": "work"}, ...}`.

## Limitations

- **Rules, not understanding.** A single call that both answers a question and does work can be
  mislabeled. Waste only counts clear repeats, so it is a lower bound.
- **Measured accuracy.** On a blind review (by an AI agent) of real calls from one office (14 days),
  about 94% of calls got the bucket the reviewer gave them; work and coordination were right 95% of the
  time, monitoring 87.5% and calls split half/half as mixed 72.5%. See [docs/accuracy.md](docs/accuracy.md).
- **Repeated office API polling is coordination**, not stall: checking the task board again and again
  counts as talking to the team.
- **Carry and base overhead are estimates.** Carry converts the coordination text still in the
  conversation into tokens, at a rate fitted per session (a default rate when a session is too short).
  After a context reset (compaction), older coordination text no longer counts. Base overhead uses each
  session's first call: its input minus the first prompt.
- **Dollars are list API prices**, from the date in `prices.json`. They match Claude Code's own cost for
  the same calls. Web search fees and Claude Code's helper calls are not in the transcripts: when Claude
  Code's cost record covers a whole session, they are added as a separate "tool side costs" line, outside
  the percentages; otherwise they are missing, and the report says for how many sessions. Models not in
  the price table (for example `gpt-*`) count tokens but no dollars; add them with `--prices`.
  Isomux's `/isomux-usage` shows higher lifetime dollars because it counts a resumed session's earlier
  cost again; its token totals match ours. For subscription users, dollars are what
  the same tokens would cost on the API, not what you pay.
- **Sessions it cannot match to an agent** (scripts, schedules, agents whose logs were deleted) are
  grouped as "Unmapped" under `--scope all`, and skipped under `--scope mine`. The data-quality box
  counts them.
- **Four sources** for now: an Isomux office, plain Claude Code, OpenAI Agents SDK traces and
  OpenTelemetry GenAI traces. From traces, base overhead, carry, waste and stall are not measured (they
  show as 0), and coordination counts only where the framework marks it. See
  [docs/sources.md](docs/sources.md).
- **The transcript format is not a stable API.** Claude Code can change it without notice; tokensplit
  skips lines it cannot read.
- **It measures agent systems, not people.** Don't use it to judge the person who runs an agent.

## Roadmap

- **v0.1** (this release): the Isomux office profiler (CLI, findings from rules, data-quality box,
  scope, overrides, dated prices with tool side costs, time windows and `compare`, the `/tokensplit`
  skill, carry in tokens, `demo` and `doctor`), plus first sources beyond Isomux: plain Claude Code
  sessions, sub-agents and agent teams (`--claude-code`), OpenAI Agents SDK traces (`--openai-agents`)
  and OpenTelemetry GenAI traces (`--otel`).
- **v0.2 Beyond Isomux** (next): capture traces with no setup (`tokensplit record`,
  [#41](https://github.com/marufzaber/tokensplit/issues/41)).
- **Later:** live view, and using the numbers to schedule agents (budgets, rebalancing, stall recovery).

Work is tracked in [issues](https://github.com/marufzaber/tokensplit/issues) and
[milestones](https://github.com/marufzaber/tokensplit/milestones).

## Related work

| Project | Overlap | Difference |
|---|---|---|
| [swarmprof](https://github.com/flipcyde101/swarmprof) | Multi-agent waste, idle time, critical path, HTML report | No coordination category |
| [AgenticLens](https://github.com/DeepAgentLabs/agenticlens) | Token waste rules, cost, run comparison | No coordination category |
| [Token Bill](https://github.com/sedai77/tokenbill-llm-agent-cost-profiler) | Cost drivers, retries, static overhead | No coordination category |
| [Gas Town](https://github.com/gastownhall/gastown) `gt costs --by-role` | Supervisor vs worker cost | Fixed roles in one tool, whole agents only |
| [AgentSight / AgentPProf](https://github.com/eunomia-bpf/agentsight) | Token flame graphs from Claude Code and Codex | You write the labeling rules |
| [When Agents Coordinate](https://arxiv.org/abs/2608.16801) | Measures coordination in agent teams | A study with its own harness, not a tool |

## Contributing

Every change goes through an issue and a pull request. Pull requests need tests and a review before
merge. Tests: `python3 -m pytest` (CI also checks coverage >= 85%). Test data must be synthetic.
Setup, the rules, and why issues must never contain real names or data: [CONTRIBUTING.md](CONTRIBUTING.md).
Security problems: report them privately, see [SECURITY.md](SECURITY.md).
Releases: [docs/releasing.md](docs/releasing.md) and [CHANGELOG.md](CHANGELOG.md).

## License

[Apache-2.0](LICENSE). See also [NOTICE](NOTICE).

Not affiliated with Anthropic or Isomux LLC. "Claude", "Claude Code" and "Isomux" are named only to say
what tokensplit works with.
