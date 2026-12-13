# Getting your data into tokensplit

tokensplit reads six kinds of input. For each one: how to get it, what the report can and cannot
label from it, and the command to run. Before a first report, run `tokensplit doctor` on the input:
it says in one line per check what is missing and how to fix it.

| Source | Command | Coordination | Carry, base overhead, waste, stall | Dollars |
|---|---|---|---|---|
| Isomux office | `tokensplit report` | full rules | yes | yes |
| Plain Claude Code | `tokensplit report --claude-code` | sub-agents and agent teams | yes | yes |
| Codex CLI (experimental) | `tokensplit report --codex` | sub-agents, messages between its agents | yes | OpenAI models |
| OpenCode (experimental) | `tokensplit report --opencode` | sub-agents | yes | Claude, OpenAI and Gemini models |
| OpenAI Agents SDK | `tokensplit report --openai-agents FILE` | hand-offs, agents as tools | no (0) | Claude, OpenAI and Gemini models |
| OpenTelemetry (GenAI) | `tokensplit record -- CMD` or `report --otel FILE` | marked hand-offs, agents as tools, plan spans | no (0) | Claude, OpenAI and Gemini models |

Without a source flag, `tokensplit report` reads the Isomux office on this machine if there is one, else
Claude Code sessions in `~/.claude` (or `$CLAUDE_CONFIG_DIR`), else Codex sessions in `~/.codex` (or
`$CODEX_HOME`), else OpenCode's database in `~/.local/share/opencode` (or `$XDG_DATA_HOME/opencode`), and
otherwise lists the flags.

`tokensplit watch` (the live view) works for every source: `--otel` and `--openai-agents` follow trace
files as they grow, and `tokensplit record --watch -- CMD` shows it while the command runs. Stall
states, "stalls in progress" and the stall lines of `tokensplit check` need an Isomux office or Claude
Code, where each call's tool results are in the log. `check`'s spend and coordination limits work for
every source, with the same flags as `report` ([budgets.md](budgets.md)).

The built-in price table has list prices for Claude, OpenAI (GPT-4o and newer on OpenAI's pricing
page) and Gemini models, from each provider's pricing page, dated. A dated snapshot id
(`gpt-4.1-2025-04-14`) takes its model's price; a variant that is not listed (`gpt-4.1-nano`) does not.
OpenAI's long-context prices (above 272K input tokens) and Gemini's (above 200K) apply per call, and
announced price changes apply from their date, by each call's time (UTC). OpenAI's 30-minute and
12-hour cache writes map to the 5m and 1h keys; a write reported without its duration uses the
30-minute rate. A provider prefix (`openai/gpt-4.1`, `models/gemini-3.8-flash`) is ignored. Batch, flex and priority tiers,
per-modality rates (audio) and cache storage fees are not counted.

Models that are not in the price table (open-weight models, for example) count tokens but no dollars.
When nothing in a report has a price, it shows shares of tokens instead. To add prices:

```bash
tokensplit prices llama-4-maverick > my-prices.json   # the models doctor names; known ones come filled in
# fill in each rate (USD per million tokens) from your provider's price page, then:
tokensplit report --openai-agents traces.jsonl --prices my-prices.json
```

`tokensplit prices` with no model prints the built-in table, the same shape.

## Isomux office

Nothing to export: run it inside the office, as an agent or on the office machine.

```bash
tokensplit doctor                       # checks ~/.isomux, the agent logs and the office API
tokensplit report --days 14 --out report.html
```

- Labels: every bucket. Agents and rooms come from the office API (`ISOMUX_AGENT_TOKEN`), and who
  causes whom comes from agent messages.
- Needs: `~/.isomux` (transcripts and agent logs) and the office API at localhost:4000.
  `--scope all` (every member's agents) is for office owners.

## Plain Claude Code (no Isomux)

Claude Code already writes every session to `~/.claude/projects/`. Nothing to export.

```bash
tokensplit doctor --claude-code         # follows $CLAUDE_CONFIG_DIR if you set it
tokensplit report --claude-code --days 14 --out report.html
```

- Labels: every bucket. The agents are "main" and each sub-agent type or teammate name, rooms are
  projects, and who causes whom runs from a session to the sub-agents it spawned and between teammates.
- Cannot label: work done outside Claude Code. Old transcripts are deleted after `cleanupPeriodDays`
  (Claude Code setting), so keep it longer than your report window.

## Codex CLI (experimental)

- Get it: nothing to set up. Codex writes one rollout per thread to `~/.codex/sessions/YYYY/MM/DD/`
  (or `$CODEX_HOME`). In an Isomux office, its Codex agents' rollouts (`~/.isomux/codex-home`) join
  `tokensplit report` with no flag, matched to their agents like Claude sessions.
- Command: `tokensplit doctor --codex`, then `tokensplit report --codex [DIR] --days 14 --out report.html`.
- Labels: the same rules as Claude Code. Shell commands are read as Bash commands (programs, office
  API calls, repeats); spawning and messaging Codex's own sub-agents is coordination. A sub-agent's
  row is its agent name (the last part of its agent path), and who causes whom follows the thread
  that spawned it or the agent whose message started a turn.
- Usage: one record per model call (Codex since August 2026); older rollouts use the per-response
  token counts, with the model from each turn's settings. A forked thread's copied history and a
  sub-agent's inherited context are not counted again; an older fork or sub-agent whose inherited
  usage cannot be told apart is left out and counted in the data-quality box.
- Cannot label: web search fees (the searches are counted, not priced; OpenAI's fee is per model).
  Compressed rollouts (`.jsonl.zst`, an optional Codex setting) need Python 3.14+ or the
  `zstandard` package; otherwise they are skipped and counted.
- Experimental: built from Codex's source (openai/codex), not yet checked against real logs. If you
  have them, a report and the `doctor` output would help confirm it.

## OpenCode (experimental)

- Get it: nothing to set up. OpenCode keeps its sessions in a SQLite database in
  `~/.local/share/opencode` (or `$XDG_DATA_HOME/opencode`; 2.x names it `opencode-v2.db`). In an Isomux
  office, its OpenCode agents' sessions (`~/.isomux/opencode/profiles/*`) join `tokensplit report` with
  no flag, matched to their agents like Claude sessions.
- Command: `tokensplit doctor --opencode`, then `tokensplit report --opencode [PATH] --days 14 --out
  report.html`. PATH is a `.db` file or a folder holding `opencode*.db`.
- Labels: the same rules as Claude Code. OpenCode's shell tool is read as a Bash command (programs,
  office API calls, repeats), its read, edit, write, search and web tools as Claude's, and spawning a
  sub-agent is coordination. A sub-agent's row is its agent's name (`general`, `explore`), and who
  causes whom follows the session that spawned it. Tools from MCP servers or plugins have no fixed
  name and take their call's label from the rest of the turn.
- Usage: one row per model call (2.x), or one `step-finish` part per call in a 1.x database; a 1.x
  session that OpenCode has migrated is read once, from 2.x. A forked session's copied history is not
  counted again. Dollars come from the price table, not from the cost OpenCode records.
- Your data: tokensplit never writes in OpenCode's folder and never locks it. A database whose
  latest rows are already in the main file is read in place; otherwise (OpenCode running, with rows
  still in its `-wal` file) it is copied to a temporary folder, read and deleted. Only the fields the
  rules need are read: ids, tool names, token counts, times, the prompt that starts a turn, a shell
  command and a failed tool's error. Other tool inputs and all tool results stay inside SQLite: the
  rules see only their length and whether two of them are the same. Never opened: OpenCode's account
  tables.
- Cannot label: retries of a tool other than the shell with a slightly different input (the input is
  not read). `tokensplit watch` does not follow OpenCode yet.
- Experimental: built from OpenCode's source (sst/opencode) and checked against a few real sessions;
  sub-agents are not yet checked against real logs. If you have them, a report and the `doctor` output
  would help confirm it.

## OpenAI Agents SDK

Add the trace processor in [`examples/openai_agents_jsonl.py`](../examples/openai_agents_jsonl.py) to
your app (copy the file next to it):

```python
from agents import add_trace_processor
from openai_agents_jsonl import JsonlTraceFile
add_trace_processor(JsonlTraceFile("agent-traces.jsonl"))   # once, at startup
```

```bash
tokensplit doctor agent-traces.jsonl
tokensplit report --openai-agents agent-traces.jsonl --out report.html
```

- The processor writes only names, models, token usage and hand-offs, never prompts, outputs or tool
  arguments.
- Labels: work and coordination. A `handoff` is a hand-off, and an agent run inside a tool is an agent
  used as a tool. Who causes whom follows those hand-offs.
- Cannot label: base overhead, carry, waste, stall. `response` spans (Responses API) carry no model name
  in the SDK's export, so their tokens count but they have no price.

## OpenTelemetry traces (LangGraph, CrewAI, the Agents SDK, your own framework)

tokensplit reads OTLP/JSON with the
[OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai)
(`gen_ai.*` attributes). The simplest way is to let tokensplit receive the traces itself:

```bash
tokensplit record -- opentelemetry-instrument python run_agents.py
```

`record` starts an OTLP/HTTP receiver on a free localhost port and runs your command with
`OTEL_EXPORTER_OTLP_ENDPOINT` (and `OTEL_TRACES_EXPORTER=otlp`,
`OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`) pointing at it. When the command exits, it writes
`traces.jsonl`, `report.html` and `report.json` to `~/tokensplit-reports/record-<time>/` (or
`--out-dir`) and prints the five-line summary. Your app still needs an OpenTelemetry SDK and a GenAI
instrumentation: `opentelemetry-instrument` (from `pip install opentelemetry-distro
opentelemetry-exporter-otlp`) sets them up from those variables, as does an `OTLPSpanExporter()` you
create in code. If no spans arrive, `record` says why in one sentence. The trace file keeps only what tokensplit
reads: span ids, names and times, the `gen_ai.*` operation, agent, model, tool, hand-off and token
attributes, and `service.name`. Prompts, outputs, tool arguments, events and every other attribute
are never written. The command's exit code is passed through.

To collect over a longer time or from several processes, use an OpenTelemetry Collector with the file
exporter:

```yaml
# collector.yaml, run with: otelcol-contrib --config collector.yaml
receivers: {otlp: {protocols: {grpc: {}, http: {}}}}
exporters: {file: {path: ./traces.jsonl}}
service: {pipelines: {traces: {receivers: [otlp], exporters: [file]}}}
```

Then point your app's OpenTelemetry SDK at it (`OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318`), with
an instrumentation for your framework that emits GenAI spans, and run:

```bash
tokensplit doctor traces.jsonl
tokensplit report --otel traces.jsonl --out report.html
```

- Needs:
  - `invoke_agent` spans with `gen_ai.agent.name` (else calls show as "Unmapped")
  - model-call spans (`chat`, `generate_content`, ...) with `gen_ai.usage.input_tokens` and `output_tokens`. The older `prompt_tokens` and `completion_tokens` names are read too.
- Labels: coordination only where the framework marks it: tools with `gen_ai.transfer.*` attributes or
  that run another agent, and `plan` spans. A framework that records no hand-offs shows 0% coordination;
  `doctor` warns about that.
- Cannot label: base overhead, carry, waste, stall (no conversation content in traces).
- Instrumentations differ. Some, for example OpenInference, use their own attribute names instead of
  `gen_ai.*`; tokensplit does not read those yet, and `doctor` says so. Run `doctor` on a small sample
  before collecting a week of traces.

## Try it with no data

```bash
tokensplit demo --out demo.html          # a synthetic week of made-up agents
```
