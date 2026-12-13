---
name: tokensplit
description: Show where this office's Claude Code spend went (work vs coordination) over the last N days (default 7) - a five-line summary in chat plus the HTML report. `/tokensplit now` shows the live view of the last hour instead.
---

# /tokensplit

Run the tokensplit report for this Isomux office and show it in chat. Arguments are optional:
`/tokensplit` (last 7 days), `/tokensplit 14` (or `14d`, `--days 14`), or a window such as
`/tokensplit --since 2026-11-01 --until 2026-11-30`. `/tokensplit now` shows the live view of the
last hour instead (step 2, then "Live view" below).

tokensplit only reads files under `~/.isomux` and calls the local office API. Never write under
`~/.isomux`.

## Steps

1. **Window.** If the only argument is `now`, do step 2 and then "Live view" below, and skip the
   other steps. If the arguments contain `--since` or `--until`, pass them on unchanged. Otherwise,
   use the first number in the arguments as the number of days. With no number, use 7.

2. **Find tokensplit.** Use the first that works:
   - `tokensplit` on the PATH (`command -v tokensplit`).
   - If `$TOKENSPLIT_HOME` points to a clone of the tokensplit repo:
     `PYTHONPATH="$TOKENSPLIT_HOME" python3 -m tokensplit`.

   Wherever the steps below say `tokensplit`, use the command you found here.

   If neither works, stop. Tell the member that tokensplit is not installed and that
   `pipx install "git+https://github.com/marufzaber/tokensplit@v0.2.0"` installs it. Do not install it yourself unless they ask.

3. **Run the report.** Write into a new folder under `~/tokensplit-reports/`, never inside a git
   repository and never under `~/.isomux`:

   ```
   OUT=~/tokensplit-reports/$(date -u +%Y-%m-%dT%H%M%SZ)
   mkdir -p "$OUT"
   tokensplit report --days 7 --out "$OUT/report.html" --json "$OUT/report.json"
   ```

   Replace `--days 7` with the window from step 1. The command needs `ISOMUX_AGENT_TOKEN`, which
   agents already have, to name agents and rooms. If the command fails, show the member the last
   few lines of its error output and stop.

4. **Summary.** Run `tokensplit summary "$OUT/report.json"`. It prints exactly five lines. Post
   them in chat **verbatim**, as plain lines, not in a code block. Do not add your own reading of
   the numbers.

5. **Attach the HTML.** Show the report in chat as a file with the office's read-file route,
   using your own agent id from your office instructions:

   ```
   curl -s -X POST "localhost:4000/api/agents/<your agent id>/read-file" \
     -H "Authorization: Bearer $ISOMUX_AGENT_TOKEN" -H 'Content-Type: application/json' \
     -d "{\"path\": \"$OUT/report.html\"}"
   ```

6. **Budgets.** If the working directory has a `tokensplit.toml` or `tokensplit.json` with a
   `[budget]` section, run `tokensplit check`. If it exits 2, post one more line: "Over budget:"
   followed by its OVER lines, verbatim (the only addition to the reply below). If it exits 0 or 1,
   or there is no `[budget]`, add nothing.

7. **Finish** with one line giving the folder path. Add: "The report names agents and rooms:
   share it only inside the office."

Keep the whole reply to the five summary lines, the file, and that last line.

## Live view (`/tokensplit now`)

After step 2, run:

```
tokensplit watch --once
```

It prints one frame of the live view: the last 60 minutes per agent (spend, rate, work vs
coordination, state, last tool). It needs `ISOMUX_AGENT_TOKEN`, like the report. If it fails, show
the member the last few lines of its error output and stop.

Post the frame **verbatim** as preformatted text (in a code block, since it is a table), without
your own reading of it. Then add one line: "Live view of the last hour; it names agents and rooms:
share it only inside the office." Do not write any file.
