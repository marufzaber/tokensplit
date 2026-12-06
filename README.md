# tokensplit

Splits an Isomux office's Claude Code spend into **work** vs **coordination** (plus coordination carry,
base overhead, monitoring, stall, waste), per room, per agent, and "who causes whom".

## Quick start

Python 3.10+, no runtime dependencies. Needs `ISOMUX_AGENT_TOKEN` for agent names and rooms.

    pip install .                                        # installs the `tokensplit` command
    tokensplit report --days 14 --out report.html --json report.json
    tokensplit render report.json report.html            # re-render a saved report
    tokensplit summary report.json                       # five lines for chat

Without installing: `python3 -m tokensplit report ...` from the repo root.
`profile.py` and `render.py` are kept as thin wrappers for the old prototype commands.

Tests: `python3 -m pytest` (CI also checks coverage >= 85%).

## Scope

By default (`--scope mine`) the report covers only the agents the office API returns for your token:
live agents in your manager's rooms and the agents your manager spawned and later removed. Every other
transcript on the machine (other members' agents, sessions with no known agent, Isomux's own chat
summaries) is skipped without being read, and the data-quality box says how many. Without a working
office API, `--scope mine` stops with an error instead of reading everything.
`--scope all` reads every transcript on the machine; it is meant for office owners.

## /tokensplit in an Isomux office

`skills/tokensplit/SKILL.md` is a skill. In any agent's chat, `/tokensplit [days]` (default 7) runs the report,
posts a five-line summary and attaches the HTML. To install it, copy the `skills/tokensplit` folder into the office's
Claude skills folder (the Skills page shows where), or create a `tokensplit` skill there with the same text.
The skill needs `tokensplit` on the PATH, or `TOKENSPLIT_HOME` set to a clone of this repo. Reports go to
`~/tokensplit-reports/`. The five lines come from `tokensplit summary report.json`.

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

## Overrides

Put a `tokensplit.toml` (Python 3.11+) or `tokensplit.json` in the working directory, or pass `--config FILE`.
User rules win over the built-in ones, and the report shows "N overrides applied" with a match count per rule
(matches are tool calls for routes and tools, and model calls for agents). `--no-config` skips the file.

    [routes]                              # office API path prefix, or host:port/path
    "/api/tasks" = "work"                 # work | coordination | monitoring
    "localhost:8080/api/sync" = "coordination"

    [tools]                               # tool name or glob
    "mcp__slack__*" = "coordination"      # work | coordination | monitoring | neutral

    [agents]                              # agent name or id: all its spend goes to one bucket
    "Lead Bot" = "coordination"

The JSON form has the same structure: `{"routes": {"/api/tasks": "work"}, ...}`.

Reads (never writes) Claude Code transcripts under ~/.isomux/provider-homes and Isomux agent logs.
Rules are deterministic; see the docstring in tokensplit/__init__.py and the "How this was measured" section of the report.
