<h1 align="center">tokensplit</h1>

<p align="center">
  <b>How much of your AI agents' spend is real work, and how much is agents talking to each other?</b>
</p>

<p align="center">
  <a href="https://github.com/marufzaber/tokensplit/actions/workflows/tests.yml"><img alt="tests" src="https://github.com/marufzaber/tokensplit/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="license: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <img alt="python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue.svg">
  <img alt="no runtime dependencies" src="https://img.shields.io/badge/dependencies-none-brightgreen.svg">
</p>

Multi-agent systems multiply cost, and much of the growth is not extra work. Agents brief each other,
ask for status, review, hand off, and every one of those messages is re-read on every later call.
Existing tools tell you **how much** each agent spent. `tokensplit` tells you **what it was spent on**.

<p align="center">
  <img src="docs/images/demo.png" alt="A tokensplit report: 25% of spend was coordination, a bucket bar, a data-quality box and the top findings" width="860">
</p>

<p align="center"><sub>The report from <code>tokensplit demo</code>: made-up agents, every bucket, real layout.</sub></p>

## Try it in 30 seconds

```bash
pipx install git+https://github.com/marufzaber/tokensplit
tokensplit demo --out demo.html        # a sample report, no data needed
```

Then on your own data:

```bash
tokensplit doctor                       # what can be read, what is missing, how to fix it
tokensplit report --days 14 --out report.html
```

`pip install git+…` works too. Python 3.10+, no runtime dependencies, and nothing leaves your machine.

## What you get

- **One number that matters:** the share of spend that went to coordination, next to real work.
- **Seven buckets:** work, coordination, coordination carry (re-reading old talk), base overhead,
  monitoring, stall and waste. [What each one means](docs/method.md#the-buckets).
- **Findings in plain words**, each with its evidence: the most coordination-heavy agents, spend started
  by other agents' messages, repeated polling, agents that pay more to re-read old talk than to talk.
- **Who causes whom:** which agent's messages triggered how much spend in which other agent.
- **Per team and per agent**, with dollars at list API prices or token shares when prices are unknown.
- **A data-quality box** that says what the report could not use and how to fix it.
- **`compare`** two reports to see what a change did: `tokensplit compare before.json after.json`.
- **Deterministic.** Fixed rules, no AI judge: the same logs always give the same numbers.
- **Private by design.** Reports hold numbers and agent, room or project names, never conversation
  text. Those names can still be private, so share reports with care.

## Works with

| Your agents run on | Command | Guide |
|---|---|---|
| [Isomux](https://github.com/nmamano/isomux) office | `tokensplit report` | [docs/isomux.md](docs/isomux.md) |
| Claude Code (sessions, sub-agents, agent teams) | `tokensplit report --claude-code` | [docs/sources.md](docs/sources.md#plain-claude-code-no-isomux) |
| OpenAI Agents SDK | `tokensplit report --openai-agents traces.jsonl` | [docs/sources.md](docs/sources.md#openai-agents-sdk) |
| Anything that emits OpenTelemetry GenAI traces (LangGraph, CrewAI, your own) | `tokensplit report --otel traces.jsonl` | [docs/sources.md](docs/sources.md#opentelemetry-traces-langgraph-crewai-the-agents-sdk-your-own-framework) |

From an Isomux office or Claude Code, every bucket is measured. From traces, coordination is counted
where the framework marks hand-offs, and carry, base overhead, waste and stall show as 0.

In an Isomux office, `tokensplit install-skill` adds a `/tokensplit` chat command that posts a five-line
summary and the report. [How it works](docs/isomux.md#the-tokensplit-chat-command).

## How it works

1. **One model call is the unit.** Token counts come straight from the logs; duplicates are counted once.
2. **Who started the turn:** a human, another agent, a reminder, a handoff, or the system.
3. **What the call did:** messaging an agent or touching the task board is coordination; editing code,
   running tests, git or research is work. A call that does both counts half and half.
4. **What it re-read:** old coordination text still in the context is charged to *coordination carry*
   on every later call. This is the hidden cost of coordination.
5. **What it cost:** tokens times a dated price table you can override.

Full detail, including what is estimated and how accurate the labels are (on real calls, about 94%
agree with a blind reviewer, an AI agent; 95% for work and for coordination):
[docs/method.md](docs/method.md) and [docs/accuracy.md](docs/accuracy.md).

## Customize

Your own labels win over the built-in rules: a `tokensplit.toml` can mark an API route, a tool or a
whole agent as work, coordination or monitoring. [docs/overrides.md](docs/overrides.md). Your own
prices: `--prices FILE`.

## Limitations, briefly

- Rules, not understanding: a call that both answers and works can be mislabeled.
- Carry and base overhead are estimates; dollars are list API prices, not your bill.
- Log formats are not stable APIs; lines tokensplit cannot read are skipped.
- It measures agent systems, not people.

More in [docs/method.md#limitations](docs/method.md#limitations).

## Roadmap

- **v0.1** (this release): the full profiler for Isomux and Claude Code, first trace sources, `demo`,
  `doctor`, `compare`, overrides, the chat command.
- **v0.2:** `tokensplit record -- <your command>` captures traces from any agent program with no setup.
- **Later:** a live view, and using the numbers to schedule agents: budgets, rebalancing, stall recovery.

Issues and milestones: [github.com/marufzaber/tokensplit/issues](https://github.com/marufzaber/tokensplit/issues).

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

Issues and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) (setup, tests, the
rules), report security problems per [SECURITY.md](SECURITY.md), and see what changed in
[CHANGELOG.md](CHANGELOG.md).

## License

[Apache-2.0](LICENSE). Not affiliated with Anthropic, OpenAI, Isomux LLC or any other project named
here; the names say only what tokensplit works with.
