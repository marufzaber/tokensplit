# Security

## What tokensplit touches

- **Reads** only: Claude Code transcripts and Isomux logs under `~/.isomux` (an Isomux office), or
  `~/.claude` (`--claude-code`), or the trace files you name (`--otel`, `--openai-agents`); a
  `tokensplit.toml` / `tokensplit.json` in the working directory or given with `--config`; a
  `--prices` file.
- **Writes** only the files you ask for (`--out`, `--json`, `render`, `demo --out`) and, with
  `tokensplit install-skill`, the skill file in your skills folder, and with `tokensplit record`, a
  folder with the received traces and the report (`--out-dir`, default under
  `~/tokensplit-reports/`). It never writes under `~/.isomux` or `~/.claude/projects`.
- **Network**: none, except for an Isomux office, where it asks the local Isomux API at
  `localhost:4000` which agents your token can see (`ISOMUX_AGENT_TOKEN`). Trace and plain Claude
  Code reports make no network calls at all. `tokensplit record` listens on a free `127.0.0.1`
  port (never other interfaces) for the traces of the command it runs, and writes only the span
  fields and attributes tokensplit reads (an allowlist: no prompts, outputs or tool arguments).
  Nothing leaves your machine: no telemetry, no update checks, no uploads.
- **Reports** hold numbers, agent names and room (or project) names, never conversation text. They
  can still be sensitive: share them only with people who may see those names.

## Reporting a vulnerability

Please report security problems privately, not in a public issue:
**[Report a vulnerability](https://github.com/marufzaber/tokensplit/security/advisories/new)**
(GitHub private vulnerability reporting).

Examples of what we want to hear about: tokensplit writing outside the files you asked for, sending
data anywhere, putting conversation text or secrets into a report, or a crafted log or trace file
that makes it run code or read files it should not.

Include the tokensplit version (`tokensplit --version`), the command, and how to reproduce it with
synthetic data. Do not attach real transcripts, traces or reports.

## Supported versions

Fixes go into the latest release only.
