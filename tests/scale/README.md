# Scale tests (#23)

Test-only tools: they are not part of the package. All data is made up and deterministic.

| File | What |
|---|---|
| `make_scale.py` | Writes synthetic input at any size: an Isomux office (a fake HOME with agent logs and Claude Code transcripts), OTLP/JSON trace files and OpenAI Agents SDK export lines. |
| `bench.py` | Runs one report on that input in its own process. It prints one JSON line with wall time, CPU time, peak memory (main process and workers) and the report.json and HTML sizes. |
| `../test_scale.py` | The smoke test: 50k calls per source, under 30 s and 400 MB per process. Opt-in with `TOKENSPLIT_SCALE=1`. CI runs it in the `scale-smoke` job. |

## Run

```bash
# The smoke test (about 30 s, including generating the data)
TOKENSPLIT_SCALE=1 python3 -m pytest -q -s tests/test_scale.py

# 1M calls by hand: the data takes about 6 GB, so put it outside the repo
python3 -I tests/scale/make_scale.py /tmp/scale --agents 1000 --calls 1000000
python3 -I tests/scale/bench.py /tmp/scale isomux          # or otel, openai
python3 -I tests/scale/bench.py /tmp/scale isomux --jobs 1 --profile   # serial, top functions on stderr
```

Set `TOKENSPLIT_SCALE_BUDGET` to change the smoke test's time budget, in seconds.

## Measured

1M calls from 1,000 agents over 7 days, on a shared 4-vCPU VM. Other jobs kept the load average at
3–5, so wall times vary from run to run:

| Source | Wall time | CPU time | Peak memory |
|---|---|---|---|
| Isomux office | 47–74 s | about 176 CPU-s | main 45 MB, each worker 30 MB |
| OpenTelemetry (I/O-bound) | 35–81 s | about 125 CPU-s | each worker 92 MB or less |
| OpenAI Agents SDK | 44–49 s | about 140 CPU-s | each worker 92 MB or less |

- The report stays small: report.json is 1.9 MB and the HTML 0.03 MB at 1M calls (isomux).
- Isomux: 47 s without the `api-request` lines that Isomux logs, 74 s with them.
- Serial (`--jobs 1`), the Isomux office takes about 120 µs per call: about 6 s for 50k calls.
- On an idle 4-CPU machine, the CPU time comes to 31–44 s. On an 8-core laptop, 1M calls should take
  about 20–25 s. That is an estimate, not a measurement.

Before #23, OpenTelemetry input used about 450 MB at 50k calls, so about 9 GB at 1M, and the Isomux
office took 8.2 s at 50k, serial.

## How it stays bounded

- Each input file is read on its own, in a worker process when there are many files
  (`tokensplit/parallel.py`). Only sums come back: per-(agent, room) bucket totals, pairs and
  counters. Call records never cross processes, so memory follows the largest single file, not the total.
- JSON-lines files are read line by line. In transcripts, lines of types the rules do not use are
  skipped without being parsed (`sources.read_entries`).
- Span attributes the rules do not read (message content, tool arguments and results) are dropped
  while reading (`otel.KEEP_ATTRS`).

Traces cut over several files (a rotating file exporter cuts the traces at each file boundary) are
handled in a second pass. The files that hold part of such a trace are summed again without it, and
the cut traces are read together. Lines that hold none of them are skipped without being parsed, and
memory grows only with the cut traces. With 50k calls in 40 files and a trace cut at every boundary,
the report took 10.7 s instead of 4.8 s for the same data cut between traces. The machine was busy
(load average 7–10). The report is the same as reading all the files at once
(`tests/test_parallel.py::test_traces_split_over_files_same_as_whole`).
