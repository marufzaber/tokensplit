# Changelog

What changed in each release, for people who use tokensplit. Newest first.
Release steps: [docs/releasing.md](docs/releasing.md).

## 0.3.1 - unreleased

Two more sources, both experimental: Codex CLI and OpenCode sessions. And `watch` stays fast on long
traces.

### New

- **Codex CLI sessions as a source, experimental** (#114): `tokensplit report --codex [DIR]` reads
  Codex rollouts (`~/.codex`, or `$CODEX_HOME`), one model call per usage record, labelled with the
  same rules as Claude Code (shell commands as Bash, Codex's own agent tools as coordination). In an
  Isomux office, Codex agents' threads join `report` with no flag, matched to their agents. A
  forked thread's copied usage and a sub-agent's inherited context are not counted twice. Web
  searches are counted, not priced. `doctor --codex` checks a Codex folder, and says so when every
  rollout is compressed and unreadable on this Python (#120). Built from Codex's source; not yet
  checked against real logs (#121).
- **OpenCode sessions as a source, experimental** (#118): `tokensplit report --opencode [PATH]` reads
  OpenCode's SQLite database (`~/.local/share/opencode`), one model call per step, 2.x and 1.x,
  labelled with the same rules as Claude Code (its shell tool as Bash, spawning a sub-agent as
  coordination). In an Isomux office, OpenCode agents' sessions join `report` with no flag, matched
  to their agents. A forked session's copied history is not counted again. The database is never
  written to or locked: it is read in place when that writes nothing, else from a temporary copy,
  made again when OpenCode writes during the copy (#124); a database still changing after five
  copies is not read, and the report and `doctor` say to run again. Tool inputs and results are
  compared inside SQLite and not read. `doctor --opencode` checks a database or folder.

### Fixes and smaller changes

- **`watch` on long traces stays fast** (#110): a redraw labels only the new calls and tools of a run
  it already knows, so one 5,000-call trace takes about 0.04 s per redraw instead of growing with the
  trace. "agent run in progress" shows the number of runs (`(3 runs)`) and counts as working for at
  most 30 minutes after its latest call. `record --watch` prints frames only when stderr is a terminal
  or `--every` is given (`--html` is written either way). Trace tool names in the "last" column are
  shown only when they are plain identifiers (else `tool`; hand-offs as `handoff`).
- Codex `apply_patch` (and OpenCode `patch`) now count as changing files, so re-running tests after a
  patch is not waste.
- **Parallel reading never forks from a busy process** (#115): worker processes now start from a
  clean forkserver (fork where that is missing, spawn on Windows), so a report run next to threads
  (`record`'s receiver, for example) can't deadlock a worker. Same results, same speed.

## 0.3.0 - 2026-12-13

Two new commands: `tokensplit watch`, a live view of what each agent is doing, and `tokensplit check`,
spend and coordination budgets that a schedule can act on. And dollars for OpenAI and Gemini models.

### New

- **`tokensplit watch`: the live view** (#87). The last hour per agent, redrawn every 30 seconds:
  spend and rate, work vs coordination, state (working, coordinating, stalled, idle), the last tool
  or office route, and stalls in progress. Reads only what transcripts gained since the last redraw.
  `--html PATH` writes a self-reloading page, `--once` prints one frame, and `/tokensplit now` posts
  it in chat.
- **`tokensplit watch` follows trace files** (#96): `--otel PATH` and `--openai-agents PATH` (a file
  or a folder) show the live view for OpenTelemetry and OpenAI Agents SDK traces, reading only what the
  files gained. An agent still running shows under "agent run in progress" until its agent span
  arrives. `watch --once --now T` gives the same totals as `report` for the hour before T.
- **`tokensplit record --watch -- <command>`** prints the live view of the command's traces to stderr
  every `--every` seconds while it runs (also `--minutes`, `--html`), then writes the report as before.
- **Budgets: `tokensplit check`** (#88). A `[budget]` section in `tokensplit.toml` sets a daily spend
  limit and a maximum coordination share for the office, a room or an agent. `tokensplit check` tests
  the last 24 hours (`--hours N`), prints OK or OVER per limit with the biggest contributor, and exits
  0, 2 (over) or 1 (error), for schedules and cron. `--json` for apps; `--init` prints a starting
  `[budget]` from your last 7 days. See docs/budgets.md.
- **`check` for schedules** (#100): `hour_usd` limits (the last 60 minutes) next to `day_usd`; agents
  stalled right now (the "Stalls in progress" of `watch`) as OVER lines, on by default (`stalls =
  false` to turn it off); and in an Isomux office, `--json` carries each agent's and room's
  `agent_id` and `room_id`, so a schedule can message the agent. docs/budgets.md has an Isomux
  schedule recipe. `check` itself never acts.
- **`tokensplit demo --live`** (#105): a made-up team (a lead, two workers, one stalled on CI, a
  reviewer) that keeps working in a temporary folder, so `tokensplit watch` and `tokensplit check`
  have something to show with no data of your own. It prints the exact commands to run against it.
  The README links a 20-second clip of `watch` on it.
- **OpenAI and Gemini list prices are built in** (#86): OpenAI Agents SDK and OpenTelemetry reports on
  GPT (GPT-4o and newer on OpenAI's pricing page) and Gemini models now show dollars. Rates come from
  each provider's pricing page, dated, with OpenAI's long-context prices above 272K input tokens and
  Gemini's above 200K. Gemini's announced price changes (Gemini 3.8 and 3.6 Flash on 2027-01-01,
  Gemini 4 cache writes on 2027-01-12) apply by each call's time.

### Fixes and smaller changes

- **A model id takes another entry's price only for a date or version suffix**: `gpt-4.1-2025-04-14`
  is priced as `gpt-4.1`, but `gpt-4.1-nano` is not.
- **Dollars for Gemini calls move on announced dates.** Calls are priced at their own time, so a report
  that spans the new year shows Gemini 3.8 and 3.6 Flash calls from 2027-01-01 at twice the December
  rate, and Gemini 4 cache writes from 2027-01-12 at 1.25x input. That is the providers' list price,
  not a tokensplit change. Your own price files can hold such changes too:
  `"changes": [{"from": "YYYY-MM-DD", ...}]`.
- **Side costs: a session's older sub-agent files are read too** (#96). A sub-agent file last written
  before the report window was skipped, but the session's cost record counts its calls, so the session
  came out unverified. Such files now count toward the session's side costs only (no calls, no
  session counts).
- **The live view's header shows tool side costs** (web search fees and helper calls) for Isomux and
  Claude Code, outside the percentages, as `report` does.
- **The OpenAI Agents SDK example exporter writes agent spans when they start**, so `watch` names a
  run in progress. A span written at start and end counts once, as its last record says. With the
  updated exporter, a run that never ended is named after its agent in `report`, not "Unmapped".
- **Side costs of running sessions are no longer missed** (#101). Claude Code writes its cost record
  now and then, and each covers the calls before it. A session's latest record is now compared with
  those calls (sub-agent calls included), not with the whole transcript, so a session still running
  when you report gets its side costs as of that record instead of counting as unverified.
- **Your own prices are named.** With `--prices FILE`, the summary, the report header and the
  data-quality box say "list API prices and FILE", not only "list API prices".
- **`tokensplit prices MODEL` fills in the models it knows** with their built-in rates (dated ids
  too), and 0 for the others.
- **A price file whose date is not YYYY-MM-DD** (such as the template's placeholder) now gets a
  warning when it is loaded.
- `tokensplit doctor` with no argument finds an Isomux office the same way `tokensplit report` does.
- `tokensplit doctor` with no data at all lists every source and its command, as `tokensplit report`
  does (#79).
- The note that Isomux's `/isomux-usage` shows higher dollars now says it applies to Isomux before
  v2026.12.8, which fixed the double counting
  ([nmamano/isomux#98](https://github.com/nmamano/isomux/issues/98)).

## 0.2.0 - 2026-12-07

- **`tokensplit record -- <command>`**: runs your app with a built-in OpenTelemetry receiver on
  localhost and writes the trace file, the HTML and JSON report and the five-line summary when it
  exits. No collector to set up. The trace file keeps only what tokensplit reads (no prompts,
  outputs or tool arguments).
- **Prices for every Claude model since Claude 3.5** (#66): Claude Sonnet 4.5 and 4, Opus 4.5, 4.1 and
  4, Sonnet 3.7 and 3.5, Haiku 3.5 and 3, Opus 3, plus Fable 5.2 and the Mythos models. Sonnet 4 and
  4.5 calls above 200K prompt tokens use the long-context prices. Sessions on these models used to
  show tokens but no dollars.
- **Fix: Claude Sonnet 5.5 cache reads cost $0.10 per million tokens, not $0.20** (#66). Reports that
  used Sonnet 5.5 showed too many dollars. Claude Code's own cost records now match on every Sonnet
  5.5 session we checked.
- **`tokensplit report` finds your data** (#67). Without a source flag it reads the Isomux office on
  the machine if there is one, else Claude Code sessions in `~/.claude` (or `$CLAUDE_CONFIG_DIR`). With neither, it lists the
  flags for each source and points to `tokensplit doctor`, instead of an error about the office API.
  `tokensplit demo` now points to `doctor` too.
- **`tokensplit prices MODEL ...`** (#69) prints a price file for `--prices` with those models' rates at
  0, ready to fill in; with no model, the built-in table. `doctor` and the data-quality box name the
  command for the models that have no price.
- **No "$0.00" when nothing has a price** (#69): the summary then gives calls and tokens only, and says
  why the shares are of tokens.
- **Report wording fits the source** (#68): Claude Code and trace reports no longer talk about an
  "office" or Isomux. The title reads "Where your agents' tokens went", the method text and the
  data-quality box leave out the Isomux-only lines, and the coordination-heavy finding compares with
  the "average for all agents". Claude Code report JSON now has `"source": "claude_code"`.
- **Cents in the HTML tables** (#76): amounts under $100 show cents, as the summary does, instead of
  rounding small amounts to $0.
- **Singular and plural** (#71): "1 model call", "8 spans in 1 export", and so on, in the summary,
  `doctor`, `record` and the report.

## 0.1.0 - 2026-12-07

The first release. tokensplit reads the logs your AI agents already write and splits their tokens,
and what those tokens would cost at list API prices, into work, coordination and a few kinds of
overhead.

### What you can measure

- **An Isomux office whose agents run Claude Code**: `tokensplit report`. By default only the agents
  your office token can see (`--scope mine`); office owners can read every transcript (`--scope all`).
- **Plain Claude Code** (no Isomux): `tokensplit report --claude-code`. Each project is a room; the
  main session, its sub-agents and agent-team teammates are the agents.
- **OpenTelemetry GenAI traces**: `tokensplit report --otel FILE_OR_FOLDER`.
- **OpenAI Agents SDK traces**: `tokensplit report --openai-agents FILE`, with an example trace
  processor in `examples/openai_agents_jsonl.py` that writes only names, models, token usage and
  hand-offs.

### The report

- Seven buckets: work, coordination, coordination carry (re-reading old coordination while working),
  base overhead, monitoring, stall and waste. From traces, base overhead, carry, waste and stall
  are not measured (they show as 0).
- An HTML report whose first screen fits without scrolling, plus `--json` for the numbers.
- Top findings from fixed rules: the most coordination-heavy agents, spend started by other agents,
  who sent the messages that caused the most spend, repeated polling, and agents that pay more to
  re-read old coordination than to coordinate.
- "Who causes whom": the spend in each agent that another agent's messages started.
- A data-quality box that says what the report could not use and how to fix it.
- Dollars at list API prices from a dated price table; `--prices FILE` adds or replaces prices.
  Web search fees and Claude Code's helper calls, read from Claude Code's own cost record, show as
  their own line, in the total but outside the bucket percentages. When nothing in a report has a
  price, the report shows shares of tokens instead of dollars and says so.
- Time windows: `--days N`, or `--since` / `--until`.
- Your own labeling rules in `tokensplit.toml` or `tokensplit.json` (routes, tools, agents).
- Large inputs: files are read in parallel worker processes (`--jobs N`) with flat memory. On a
  4-CPU machine, 1 million model calls take 35–80 s, depending on the source and the load.

### Other commands

- `tokensplit doctor`: checks your data source and says what is missing and how to fix it.
- `tokensplit demo`: a sample report from a synthetic week of made-up agents, no data needed.
- `tokensplit summary report.json`: five lines for a chat.
- `tokensplit compare before.json after.json`: what changed between two reports.
- `tokensplit render report.json report.html`: re-render a saved report.
- `tokensplit install-skill`: installs the `/tokensplit` skill for Claude Code agents.

### Install

`pipx install git+https://github.com/marufzaber/tokensplit`, or download the wheel from this
release and `pipx install` it. Python 3.10 or newer, no other dependencies. Not on PyPI yet.

### Known limits

- Labels come from fixed rules, not understanding; a call that both talks and works can be
  mislabeled. Waste counts only clear repeats.
- Carry and base overhead are estimates. Web search fees and helper calls count only for sessions
  whose cost record is complete; they cannot be split into buckets.
- Measured on one office: about 94% of calls get the bucket a blind reviewer (an AI agent) gives
  them; work and coordination 95%, monitoring 87.5%, calls split half/half 72.5%. See
  `docs/accuracy.md`.
- Claude Code's transcript format is not a stable API; lines tokensplit cannot read are skipped.
- The report names your agents and rooms (projects, for plain Claude Code): share it with care.
- It measures agent systems, not people. Don't use it to judge the person who runs an agent.
