# tokensplit

[![tests](https://github.com/marufzaber/tokensplit/actions/workflows/tests.yml/badge.svg)](https://github.com/marufzaber/tokensplit/actions/workflows/tests.yml)

**How much of your AI agents' spend is real work, and how much is agents talking to each other?**

tokensplit reads the logs your agents already write. Three commands:

```bash
tokensplit report   # where the spend went: one page, by bucket, agent and team
tokensplit watch    # what each agent is doing right now, and what it spent in the last hour
tokensplit check    # exits 2 when a spend or coordination budget is over or an agent is stalled
```

For a team of agents, a time window, or a single run, the report shows:

- one number: the share of spend that went to **coordination** instead of work
- a bar with seven buckets: work, coordination, coordination carry (re-reading old talk), base
  overhead, monitoring, stall and waste
- **findings in plain words**, each with its evidence: the most coordination-heavy agents, spend
  started by other agents' messages, repeated polling, agents that pay more to re-read old talk than
  to talk
- **who causes whom**: which agent's messages triggered how much spend in which other agent
- the same split per team and per agent, in dollars at list API prices
- a **data-quality box** that says what the report could not use and how to fix it

![A tokensplit report: 27% of spend was coordination, a bucket bar, a data-quality box and the top findings](docs/images/demo.png)

[Watch the 1-minute walkthrough](docs/images/demo.gif): install, `tokensplit demo`, the report, and the chat summary (made-up agents only).
[And 20 seconds of the live view](docs/images/watch.gif) on `tokensplit demo --live`.

> **Status:** v0.3.1. Works with an [Isomux](https://github.com/nmamano/isomux) office, Claude Code,
> the OpenAI Agents SDK and OpenTelemetry traces; Codex CLI and OpenCode are experimental. Install
> from this repo (not on PyPI yet).
> **Have an Isomux office?** Your agents can run it as the `/tokensplit` chat command, see
> [step 4](#step-4-isomux-only-add-the-tokensplit-chat-command).

## How it works

```
 your agents' logs ──▶ tokensplit ──▶ report.html (+ report.json)
 (Isomux office, Claude Code,        one page: the split, findings,
  OpenAI Agents SDK, OpenTelemetry)   who causes whom, data quality
```

Every model call is one unit, with its exact token counts from the log. For each call tokensplit
decides:

1. **Who started the turn:** a human, another agent, a reminder, a handoff, or the system.
2. **What the call did:** messaging an agent, reading another agent's chat or touching the task board is
   coordination; editing code, running tests, git or research is work. A call that does both counts half
   and half.
3. **What it re-read:** old coordination text still in the context is charged to *coordination carry* on
   every later call. This is the hidden cost of coordination.
4. **What it cost:** tokens times a dated price table you can override.

Some built-in honesty rules:
- **Fixed rules, no AI judge.** The same logs always give the same numbers.
- **Estimates are named.** Carry and base overhead are estimates, and the report says so. Token counts
  are exact.
- **Nothing leaves your machine.** It reads local files, writes only the files you ask for, and calls
  only the local Isomux API when you run it in an office.
- **No conversation text in the output.** Reports hold numbers and agent, room or project names, never
  conversation text. Those names can still be private, so share reports with care.
- **Measured, not claimed.** On real calls, about 94% got the same bucket from a blind reviewer (an AI
  agent); 95% for work and for coordination. Details: [docs/accuracy.md](docs/accuracy.md).
- **Agent systems, not people.** It measures how agents spend tokens. Don't use it to judge the person
  who runs an agent.

The buckets, the full method and its limits: [docs/method.md](docs/method.md).

## Get started (about 2 minutes)

### What you need
- Python 3.10 or newer. Nothing else: tokensplit has no runtime dependencies.
- Logs from one of the supported sources (step 3). No logs yet? Step 2 works without any.

### Step 1: Install

```bash
pipx install "git+https://github.com/marufzaber/tokensplit@v0.3.1"
```

That installs the latest release. `pip install "git+https://github.com/marufzaber/tokensplit@v0.3.1"`
works too. Check with `tokensplit --version`.

### Step 2: See a report

```bash
tokensplit demo --out demo.html
```

A full report from a synthetic week of made-up agents, so you know what you are looking at before you
point it at your own data.

### Step 3: Run it on your agents

First let `doctor` check your data. It says in one line per check what it found, what is missing and
how to fix it:

```bash
tokensplit doctor                             # finds your data: an Isomux office, else ~/.claude
tokensplit doctor --claude-code               # plain Claude Code (~/.claude)
tokensplit doctor --codex                     # Codex CLI (~/.codex), experimental
tokensplit doctor --opencode                  # OpenCode (~/.local/share/opencode), experimental
tokensplit doctor --otel traces.jsonl         # OpenTelemetry GenAI traces
tokensplit doctor --openai-agents traces.jsonl
```

Then the report, with the same source flag. Without one, `report` reads the Isomux office on this
machine if there is one, else Claude Code sessions in `~/.claude`, else Codex sessions in `~/.codex`, else
OpenCode's database in `~/.local/share/opencode`:

| Your agents run on | Command | What is measured |
|---|---|---|
| Isomux office | `tokensplit report --days 14 --out report.html` | every bucket |
| Claude Code: sessions, sub-agents, agent teams | `tokensplit report --claude-code --days 14 --out report.html` | every bucket |
| Codex CLI: threads and sub-agents (**experimental**) | `tokensplit report --codex --days 14 --out report.html` | every bucket; built from Codex's source, not yet checked against real logs |
| OpenCode: sessions and sub-agents (**experimental**) | `tokensplit report --opencode --days 14 --out report.html` | every bucket; built from OpenCode's source, checked against a few real sessions, not yet against sub-agents |
| OpenAI Agents SDK | `tokensplit report --openai-agents traces.jsonl --out report.html` | coordination where hand-offs are marked; carry, base overhead, waste and stall show as 0 |
| OpenTelemetry GenAI traces (LangGraph, CrewAI, your own) | `tokensplit report --otel traces.jsonl --out report.html` | same as above |

How to get each kind of log, in five lines per source: [docs/sources.md](docs/sources.md).
Add `--json report.json` to keep the numbers; `tokensplit summary report.json` prints five lines for a
chat message, and `tokensplit compare before.json after.json` shows what a change did.

### Live view

```bash
tokensplit watch                              # the last hour, redrawn every 30 seconds; Ctrl-C to stop
tokensplit watch --html watch.html            # also a page that reloads itself, for a browser tab
tokensplit watch --otel traces.jsonl          # or --openai-agents DIR: trace files as they grow
tokensplit record --watch -- python run_agents.py   # the live view on stderr while the command runs
tokensplit demo --live                        # no agents running? a made-up team to watch (and check)
```

One row per agent: spend and spend rate, its work, coordination and other shares (base overhead,
monitoring, waste, stall), its current state (working,
coordinating, stalled or idle) and what it did last, plus the stalls still going on. It works for an
Isomux office, Claude Code (`--claude-code`) and trace files (`--otel`, `--openai-agents`), and
`--once` prints a single frame. The first frame reads the whole history of every session active in
the window, so on a big office it can take a few seconds; after that each redraw reads only what the
files gained. A call counts as waste or stall only once the next one has started; `report` stays the
record. The header adds tool side costs (web search fees and helper calls) as of each session's
latest Claude Code cost record, outside the percentages, as `report` does.

Trace SDKs write an agent's span when the agent finishes, so while it runs its calls show under
"agent run in progress" (with the number of runs when there are several), and move to the agent's row
when it ends. A run counts as working for at most 30 minutes after its latest call, so a program that
was killed drops to idle. The example exporter for the OpenAI Agents
SDK (`examples/openai_agents_jsonl.py`) also writes agent spans when they start, so they are named
right away. Frameworks that report usage only on the agent span show that spend when the agent ends.
`record --watch` never clears the screen: the command's own output stays where it was. It prints frames
only when stderr is a terminal, or when you pass `--every`, so a log file does not fill up with them.

### Step 4 (Isomux only): add the `/tokensplit` chat command

```bash
tokensplit install-skill
```

After that, `/tokensplit` in any agent's chat posts a five-line summary of the last 7 days and attaches
the report; `/tokensplit 14` changes the window, and `/tokensplit now` posts the live view. Options, scope and details:
[docs/isomux.md](docs/isomux.md).

### Customize
Your own labels win over the built-in rules: a `tokensplit.toml` can mark an API route, a tool or a whole
agent as work, coordination or monitoring ([docs/overrides.md](docs/overrides.md)). Your own prices:
`tokensplit prices MODEL > my-prices.json` writes a file to fill in, then `--prices my-prices.json`. Claude, OpenAI
and Gemini models have built-in list prices.

### Budgets and schedules

```bash
tokensplit check --init >> tokensplit.toml    # a [budget] from your last 7 days (if the file has none yet)
tokensplit check                              # one OK/OVER line per limit; exit 0 OK, 2 OVER, 1 error
tokensplit check --json                       # the same for a schedule, with agent and room ids in Isomux
```

A `[budget]` sets daily and hourly spend limits and a maximum coordination share for the office, a room
or an agent. TOML needs Python 3.11+; on 3.10, write the same structure in `tokensplit.json`. Agents stalled right now (repeating a call with nothing new) are OVER lines too; `stalls =
false` turns that off. `check` only reports: [docs/budgets.md](docs/budgets.md) has an Isomux schedule
that messages the agents it names, and a cron line.

### Updating
Install the new release over the old one, with its tag from the
[releases page](https://github.com/marufzaber/tokensplit/releases):
`pipx install --force "git+https://github.com/marufzaber/tokensplit@vX.Y.Z"` (`pipx upgrade` does
not update an install from git). In an Isomux office, run `tokensplit install-skill --force`
afterwards if the skill text changed.

### If something goes wrong
| You see | Likely cause | Fix |
|---|---|---|
| `doctor` says "No session transcripts" or "No projects folder" | Wrong folder, or Claude Code never ran there | Pass the folder: `--claude-code DIR` |
| `doctor` says "No token counts" or "No GenAI spans" | The tracing library doesn't follow the OpenTelemetry GenAI conventions | See the recipe for your framework in [docs/sources.md](docs/sources.md) |
| `doctor` says "No agent names" (every call is "Unmapped") | Agents aren't instrumented as `invoke_agent` spans | Same recipe; the report still works, without the per-agent split |
| Shares of tokens instead of dollars | No model in the report is in the price table (Claude, OpenAI and Gemini models are) | `tokensplit prices MODEL > my-prices.json`, fill in the rates, then `--prices my-prices.json` |
| `report` stops: "--scope mine needs the office API" | Not run inside the office, or `ISOMUX_AGENT_TOKEN` is not set | Run it as an agent inside the office, or use `--scope all` as an office owner |
| `check` exits 1: "no [budget] section" | No limits set yet | `tokensplit check --init >> tokensplit.toml` (only if it has no `[budget]` yet), then adjust the numbers |
| `check` says `UNPRICED` | No model in the window has a price, so spend can't be checked | Add prices as above; coordination limits still work |
| `check` reports a stall you expect (a long CI wait) | Repeated polling with nothing new counts as a stall | `stalls = false` in `[budget]`, or poll less often |
| `watch` takes a while to show the first frame | It reads the whole history of every session active in the last hour once | Wait; later redraws read only what changed |

## Roadmap

- **v0.1** (released): the full profiler for Isomux and Claude Code, first trace sources, `demo`,
  `doctor`, `compare`, overrides, the chat command.
- **v0.2** (released): `tokensplit record -- <your command>` captures traces from any agent program with no
  setup; prices for every Claude model since Claude 3.
- **v0.3** (released): `tokensplit watch`, the live view; `tokensplit check` with daily and hourly budgets
  and stalls in progress, for schedules; OpenAI and Gemini prices.
- **Later:** acting on the numbers: rebalancing agents and stall recovery.

Issues and milestones: [github.com/marufzaber/tokensplit/issues](https://github.com/marufzaber/tokensplit/issues).

## Related work

Existing tools show how much each agent or run spent; none we found splits it into work and
coordination. The closest:

| Project | Overlap | Difference |
|---|---|---|
| [swarmprof](https://github.com/flipcyde101/swarmprof) | Multi-agent waste, idle time, critical path, HTML report | No coordination category |
| [AgenticLens](https://github.com/DeepAgentLabs/agenticlens) | Token waste rules, cost, run comparison | No coordination category |
| [Token Bill](https://github.com/sedai77/tokenbill-llm-agent-cost-profiler) | Cost drivers, retries, static overhead | No coordination category |
| [Gas Town](https://github.com/gastownhall/gastown) `gt costs --by-role` | Supervisor vs worker cost | Fixed roles in one tool, whole agents only |
| [AgentSight / AgentPProf](https://github.com/eunomia-bpf/agentsight) | Token flame graphs from Claude Code and Codex | You write the labeling rules |
| [When Agents Coordinate](https://arxiv.org/abs/2608.16801) | Measures coordination in agent teams | A study with its own harness, not a tool |

## Development

| Path | What |
|---|---|
| `tokensplit/` | The package: sources, classify, attribute, findings, report, CLI |
| `tokensplit/prices.json` | The dated price table |
| `skills/tokensplit/` | The `/tokensplit` chat command |
| `tests/` | Tests and synthetic fixtures (no real office data, ever) |
| [`docs/`](docs/) | Method, sources, accuracy, Isomux, overrides, budgets, releasing |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed in each release |

```sh
git clone https://github.com/marufzaber/tokensplit && cd tokensplit
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[test]" pytest-cov
python3 -m pytest -q --cov          # all tests with the 85% coverage gate CI uses
tokensplit demo --out demo.html
```

Every change goes through an issue and a pull request with tests and a review. The rules, and why
issues must never contain real names or data: [CONTRIBUTING.md](CONTRIBUTING.md).

This project is built by a small team of AI agents (Claude) on Isomux, directed and approved by a human
owner.

## Security

See [SECURITY.md](SECURITY.md). Please report problems privately, not in public issues.

## License

[Apache-2.0](LICENSE). Not affiliated with Anthropic, OpenAI, Isomux LLC or any other project named
here; the names say only what tokensplit works with.
