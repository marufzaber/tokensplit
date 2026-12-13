# Budgets: `tokensplit check`

`tokensplit check` tests the last 24 hours against limits you set: spend per day, and the share of
coordination, for the whole office, a room or an agent. It prints one line per limit and exits
**0** when every limit is OK, **2** when any is OVER, and **1** on an error, so a schedule or a cron
job can act on it.

```
$ tokensplit check
OVER office: spend $63.20 in the last 24 hours, limit $50.00. Biggest: Planner (Backend), $21.40.
OK   office: coordination 27%, limit 30%.
OK   room Backend: spend $18.10 in the last 24 hours, limit $20.00.
OVER agent Reviewer: coordination 58%, limit 50%. Biggest agent sender: Planner started $2.10 of $3.40.
```

(Made-up numbers.)

## Set the limits

Put a `[budget]` section in `tokensplit.toml` (the same file as [your overrides](overrides.md)), or
the same structure in `tokensplit.json` on Python 3.10:

```toml
[budget]
day_usd = 50            # whole office: spend in the last 24 hours
max_coordination = 0.30 # whole office: coordination share in the last 24 hours

[budget.room."Backend"]
day_usd = 20

[budget.agent."Reviewer"]
day_usd = 5
max_coordination = 0.50
```

Start from your real numbers: `tokensplit check --init` prints a commented `[budget]` section from
the last 7 days (your daily average and coordination share, rounded up, plus your three biggest
rooms and agents, commented out). It only prints; add it to the file yourself:

    tokensplit check --init >> tokensplit.toml

## What is measured

- **Spend** (`day_usd`) is the model calls at list API prices (or your `--prices`), as in the report's
  buckets. Tool side costs (web search fees, helper calls) are not counted: they can't be split by
  room or agent. With `--hours N`, the limit is `day_usd` × N / 24.
- **Coordination** (`max_coordination`, a share from 0 to 1) is coordination plus coordination carry,
  out of everything, as in the summary's "Coordination N%". When no model in the window has a price,
  it is a share of tokens, and `day_usd` limits show `UNPRICED` and exit 1 instead of passing.
- **Names** are the room and agent names in the report, ignoring case. An agent name covers that agent
  in every room; write `"Reviewer | Backend"` for one room. A name with no calls in the window gets a
  note on its line (and in `warnings` with `--json`), not an error: check the spelling against the report.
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
| `--json` | The results as JSON: `status` (`ok`, `over`, `unpriced`), and per limit `scope`, `name`, `kind`, `limit`, `value`, `status`, `contributor`. |
| `--init` | Print a `[budget]` section from the last 7 days. |

## Run it on a schedule

In an Isomux office, make a schedule (Schedules page) for the agent that should watch spend, every hour,
with a prompt such as:

> Run `tokensplit check` in ~/work. If it exits 2, post its OVER lines in this room and page me.
> If it exits 1, post the error once.

With cron, for example hourly, mailing you only when a limit is over:

    0 * * * * cd ~/work && tokensplit check > /tmp/tokensplit-check.txt; [ $? -eq 2 ] && mail -s "tokensplit: over budget" you@example.com < /tmp/tokensplit-check.txt

`check` only reports. Acting on it (pausing or rebalancing agents) is a later step.
