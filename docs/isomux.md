# tokensplit in an Isomux office

Run it as an agent inside the office, or anywhere `ISOMUX_AGENT_TOKEN` and `~/.isomux` are available.

```bash
tokensplit report --days 14 --out report.html --json report.json
tokensplit summary report.json      # five lines for chat
```

## Options

| Option | What it does |
|---|---|
| `--days N` | Look back N days (default 14). |
| `--since`, `--until` | A fixed window: `YYYY-MM-DD` or an ISO time, UTC unless a zone is given. A bare `--until` date includes that whole day. |
| `--scope mine` | Default. Only the agents the office API shows for your token. See [Scope](isomux.md#scope). |
| `--scope all` | Every transcript on the machine. For office owners. |
| `--config FILE`, `--no-config` | Your own labeling rules. See [Overrides](overrides.md). |
| `--prices FILE` | Your own prices, laid over the built-in table. `tokensplit prices MODEL` writes a file to fill in. |
| `--claude-code [DIR]` | Read plain Claude Code sessions instead of the office (DIR defaults to `~/.claude`). See [Plain Claude Code](sources.md#plain-claude-code-no-isomux). |
| `--openai-agents PATH` | Read OpenAI Agents SDK trace exports instead of the office. See [OpenAI Agents SDK traces](sources.md#openai-agents-sdk). |
| `--jobs N` | Worker processes for reading files (default: the number of CPUs, at most 8; `1`: none). Workers start only when there are many files (32 transcripts, or 4 trace files). |
| `--otel PATH` | Read OpenTelemetry traces instead of the office. See [OpenTelemetry traces](sources.md#opentelemetry-traces-langgraph-crewai-the-agents-sdk-your-own-framework). |

Other commands:

```bash
tokensplit watch                                 # the live view: each agent's last hour, redrawn every 30 s
tokensplit check                                 # budgets: exit 2 when a limit is over or an agent is stalled
tokensplit compare before.json after.json        # what changed between two reports
tokensplit render report.json report.html        # re-render a saved report
tokensplit demo --out demo.html                  # a synthetic week of made-up agents, every bucket
```

`compare` shows each bucket's share and dollars in both reports, and which findings appeared, went
away or stayed. `watch` and `check` use the same office API and `--scope` as `report`.

### Budgets on a schedule

`tokensplit check --json` gives each agent's and room's `agent_id` and `room_id` as the office API knows
them, so an Isomux schedule can message the agent that is over a limit or stalled. tokensplit never does
that itself. [budgets.md](budgets.md#an-isomux-schedule-that-messages-the-agents-check-names) has the
schedule's prompt and the `POST /api/cronjobs` call.

### What it reads and writes

It **only reads**: files under `~/.isomux`, the agent list from the local office API, a
`tokensplit.toml`/`.json` in the working directory or given with `--config`, and a `--prices` file. It never
writes under `~/.isomux`, and it makes no network calls except to the local Isomux API at
`localhost:4000`. With `--claude-code` it reads only `~/.claude/projects` (or the folder you give); with
`--otel` or `--openai-agents`, only the trace files you name. Those three never call the office API.
Config and price files are read the same way for every source.

The report contains numbers, agent names and room names, never conversation text. It names your agents
and rooms, so share it with care.

## Scope

By default (`--scope mine`) the report covers only the agents the office API returns for your token:
live agents in your manager's rooms and the agents your manager spawned and later removed. Every other
transcript on the machine (other members' agents, sessions with no known agent, Isomux's own chat
summaries) is skipped without being read, and the data-quality box says how many. Without a working
office API, `--scope mine` stops with an error instead of reading everything.

`--scope all` reads every transcript on the machine. It is meant for office owners.

## The /tokensplit chat command

`skills/tokensplit/SKILL.md` is a skill. In any agent's chat, `/tokensplit` runs the report for the last
7 days, posts a five-line summary and attaches the HTML. `/tokensplit 14` sets the number of days;
`/tokensplit --since 2026-11-01 --until 2026-11-30` sets a window. `/tokensplit now` posts the live view
instead: one frame of `tokensplit watch --once` (the last 60 minutes per agent), with no file written.
When the agent's working folder has a `tokensplit.toml` with a `[budget]`, the report also runs
`tokensplit check` and adds an "Over budget:" line if a limit is over.

To install it, run `tokensplit install-skill`. It writes `~/.claude/skills/tokensplit/SKILL.md`; use
`--dir` for another skills folder (in an Isomux office, the Skills page shows where), and `--force` to
replace a copy you edited. Or create a `tokensplit` skill there with the same text. The skill needs `tokensplit`
on the PATH, or `TOKENSPLIT_HOME` set to a clone of this repo. Reports go to `~/tokensplit-reports/`.
