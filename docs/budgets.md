# Budgets: `tokensplit check`

`tokensplit check` tests the last 24 hours against limits you set: spend per day and per hour, and
the share of coordination, for the whole office, a room or an agent. It also reports agents stalled
right now (on by default; `stalls = false` turns it off). It prints one line per limit and exits
**0** when every limit is OK, **2** when any is OVER, and **1** on an error, so a schedule or a cron
job can act on it.

```
$ tokensplit check
OVER office: spend $63.20 in the last 24 hours, limit $50.00. Biggest: Planner (Backend), $21.40.
OK   office: coordination 27%, limit 30%.
OK   room Backend: spend $18.10 in the last 24 hours, limit $20.00.
OVER agent Reviewer: coordination 58%, limit 50%. Biggest agent sender: Planner started $2.10 of $3.40.
OK   office: spend $4.10 in the last hour, limit $10.00.
OVER agent Worker 2 (Backend): stalled for 12 min, 7 repeated Bash: gh calls with nothing new ($0.84).
```

(Made-up numbers.)

## Set the limits

Put a `[budget]` section in `tokensplit.toml` (the same file as [your overrides](overrides.md)), or
the same structure in `tokensplit.json` on Python 3.10:

```toml
[budget]
day_usd = 50            # whole office: spend in the last 24 hours
hour_usd = 10           # whole office: spend in the last 60 minutes
max_coordination = 0.30 # whole office: coordination share in the last 24 hours
stalls = true           # stalls in progress are OVER lines (the default)

[budget.room."Backend"]
day_usd = 20
hour_usd = 5

[budget.agent."Reviewer"]
day_usd = 5
max_coordination = 0.50
```

Start from your real numbers: `tokensplit check --init` prints a commented `[budget]` section from
the last 7 days (your daily average and coordination share, rounded up, plus your three biggest
rooms and agents, commented out). It only prints; add it to the file yourself, once (a second
`[budget]` in the same file is a TOML error):

    tokensplit check --init >> tokensplit.toml

## What is measured

- **Spend** (`day_usd`) is the model calls at list API prices (or your `--prices`), as in the report's
  buckets. Tool side costs (web search fees, helper calls) are not counted: they can't be split by
  room or agent. With `--hours N`, the limit is `day_usd` × N / 24. `hour_usd` is always the last 60
  minutes, so a runaway hour shows before the day's limit is reached.
- **Coordination** (`max_coordination`, a share from 0 to 1) is coordination plus coordination carry,
  out of everything, as in the summary's "Coordination N%". When no model in the window has a price,
  it is a share of tokens, and `day_usd` limits show `UNPRICED` and exit 1 instead of passing.
- **Names** are the room and agent names in the report, ignoring case. An agent name covers that agent
  in every room; write `"Reviewer | Backend"` for one room. A name with no calls in the window gets a
  note on its line (and in `warnings` with `--json`), not an error: check the spelling against the report.
- **Stalls in progress** are the ones `tokensplit watch` lists under "Stalls in progress": an agent
  whose last 2 settled calls repeated something with nothing new (a polling loop, the same failing
  command), the last of them in the past 5 minutes. Each is an OVER line with the agent, the repeated
  tool, how many calls and for how long. Stalls are on by default, because a stall is what a check
  exists to catch; `stalls = false` in `[budget]` turns them off. Isomux and Claude Code only: traces
  have no stall measure.
- **Biggest contributor** on an OVER line: for the office or a room, the agent that spent the most (or
  coordinated the most); for an agent, the other agent whose messages started the biggest part of its
  spend, out of its total ("Most of it started by …" only when that is more than half).

## Options

`check` reads the same sources as `report`, with the same flags: no flag for the Isomux office on this
machine (else `~/.claude`), `--claude-code`, `--otel`, `--openai-agents`, `--scope`, `--prices`,
`--config`. Also:

| Option | What it does |
|---|---|
| `--hours N` | The window, ending now (default 24). |
| `--json` | The results as JSON, for schedules and apps (below). |
| `--init` | Print a `[budget]` section from the last 7 days. |

## JSON

`tokensplit check --json` prints `{"window", "hours", "config", "status", "results", "warnings"}`.
`status` is `ok`, `over` or `unpriced`. Each result has:

| Field | What |
|---|---|
| `kind` | `day_usd`, `hour_usd`, `max_coordination` or `stall` |
| `scope`, `name` | `office` (name `null`), `room` or `agent`, and the name from your config (for a stall, the agent's) |
| `status` | `OK`, `OVER` or `UNPRICED` |
| `limit`, `limit_window`, `value` | The limit, the limit for this window, and the actual spend (dollars) or share (0 to 1) |
| `contributor` | On OVER: `{kind, name, value, agent, …}`, the biggest agent or the biggest agent sender |
| `room`, `what`, `count`, `minutes`, `cost` | Stalls: the agent's room, the repeated tool, how many calls, for how long, and their cost |
| `agent_id`, `room_id` | Isomux only: the ids the office API gave, on agent and room results, stalls and contributors. An agent name found in several rooms gets `agents: [{agent_id, room_id}]` instead |

The ids are the only office details in the JSON beyond the names in your report, so a schedule can
message the agent or stop its turn.

## Run it on a schedule

`check` only reports: it never messages, stops or changes an agent. A schedule can, with the JSON.

### An Isomux schedule that messages the agents `check` names

On the Automations page, Schedules tab, make a schedule that runs a session every 60 minutes, in the
folder that holds your `tokensplit.toml`, in the room the agents work in. Its prompt, for example:

> Run `tokensplit check --json` in this folder. If it exits 0, stop without a reply.
> If it exits 1, post its error output in the room once and stop.
> If it exits 2, then for each result with `"status": "OVER"`:
> - `kind` is `stall` and it has an `agent_id`: message that agent (`POST localhost:4000/api/agents/<agent_id>/messages`,
>   text body): "tokensplit: you have repeated <what> <count> times in <minutes> minutes with nothing new.
>   Change your approach, or stop and report what you are waiting for."
> - otherwise, if `contributor.agent_id` is set: message that agent with that result's line from
>   `tokensplit check` (without `--json`), and say which limit it is.
>
> Then post all OVER lines in the room. Do not stop, move or reconfigure any agent.

The same as an API call, from an agent that may create schedules:

```
curl -s -X POST localhost:4000/api/cronjobs -H "Authorization: Bearer $ISOMUX_AGENT_TOKEN" \
  -H 'Content-Type: application/json' -d @- <<'EOF'
{"name": "tokensplit budgets", "schedule": {"type": "interval", "minutes": 60},
 "prompt": "<the prompt above>", "cwd": "/home/you/work",
 "modelFamily": "<as for your agents>", "effort": "low", "permissionMode": "bypassPermissions"}
EOF
```

Messaging an agent costs model calls in that agent, which tokensplit counts as coordination: keep the
interval at an hour or more.

### cron

Hourly, mailing you only when a limit is over:

    0 * * * * cd ~/work && tokensplit check > /tmp/tokensplit-check.txt; [ $? -eq 2 ] && mail -s "tokensplit: over budget" you@example.com < /tmp/tokensplit-check.txt

