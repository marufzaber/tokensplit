# Show HN launch kit

For the v0.3.1 launch. Every number here comes from `tokensplit demo` (a synthetic week of made-up
agents). Never post numbers from a real office or a real user's logs.

**Install line:** use exactly what the README says on launch day. Below it is
`pipx install tokensplit-cli`, which assumes the package is on PyPI (#65). If it is not, use
`pipx install "git+https://github.com/marufzaber/tokensplit@v0.3.1"` everywhere instead (a plain
`git+…` URL installs unreleased main).

## Title options

1. `Show HN: Tokensplit – how much of your AI agents' spend is agents talking` (73)
2. `Show HN: Tokensplit – split multi-agent LLM spend into work and coordination` (76)
3. `Show HN: How much of a multi-agent system's token spend is coordination?` (72)

**Recommendation: 2.** It says what the tool does in plain words, names the one idea that is new
(work vs coordination), and stays under 80 characters. Option 3 reads as a question, which HN tends to
treat as a blog post rather than something to try. Option 1 is catchier but vaguer about what you get.

## The post (link: https://github.com/marufzaber/tokensplit)

> Multi-agent setups cost more, and most tools only say how much each agent
> spent. I wanted to know what it was spent on: real work, or agents briefing each other, asking for
> status and handing off.
>
> tokensplit reads the logs your agents already write and splits every model call into seven buckets:
> work, coordination, "coordination carry" (old coordination text re-read on every later call), base
> overhead, monitoring, stall and waste. Fixed rules, not an AI judge, decide the bucket from who
> started the turn and what its tools did.
>
> It reads Claude Code (including sub-agents and agent teams), Isomux offices, Codex CLI and OpenCode
> (experimental), OpenAI Agents SDK and OpenTelemetry traces; `tokensplit record` collects traces for
> you. `tokensplit watch` shows a live view of the last hour, and `tokensplit check` compares the last
> day against spend and coordination limits you set. It runs locally, has no runtime dependencies, and
> reports never contain conversation text.
>
> It does not understand meaning: on one reviewed sample, about 94% of calls matched a blind
> reviewer. Dollars are list API prices, not your bill.
>
> Try it without data: `pipx install tokensplit-cli && tokensplit demo`.
> I'd love feedback on the buckets and on which frameworks to read next.

(About 198 words.)

## What to expect (for Owner)

**When to post.** Tuesday to Thursday, 8–10 am US Eastern. Avoid Friday afternoon, weekends and US
holidays. Post once; if it gets no traction, don't repost the same day.

**Before posting.**
- Check the install line and `tokensplit demo` work on a clean machine.
- Make sure the README screenshot loads and the repo is public.
- Have a couple of hours free after posting: the first hour decides most of it.

**Replying.**
- Answer every real question, short and plain. Thank people for bug reports and open an issue for each.
- Agree with fair criticism; say what is planned or that it is a known limit. Don't argue.
- Never post numbers from your own office or anyone's logs. Use the demo, or say "in the demo".
- Don't ask anyone to upvote, and don't ask friends to comment. HN penalizes both.
- It's fine to say the project was built with a small team of AI agents; it is in the README.

## Five likely questions

**1. Privacy: does it send my logs anywhere?**
No. It reads local files and writes only the report you ask for. The only network call is to the
local Isomux API on `localhost:4000`, and only when you run it in an Isomux office. `tokensplit record`
listens on 127.0.0.1 only, and its trace file keeps only ids, names, times, models, token counts and
hand-offs: prompts, outputs and tool arguments are never written. For OpenCode it opens only the
session tables of OpenCode's database, which also holds account tokens. The report holds
numbers and agent, room or project names, never conversation text. Those names can still be private,
so share reports with care.

**2. Accuracy: how do you know the labels are right?**
We measured it once: a blind reviewer (an AI agent) labeled a stratified sample of real calls without
seeing tokensplit's label. About 94% matched overall, 95% for work and for coordination. The samples
are small and from one setup, so treat it as a rough guide. Method and numbers: `docs/accuracy.md`.
Labels are fixed rules, so you can read and override them (`tokensplit.toml`).

**3. Why not Langfuse (or another LLM observability tool)?**
Those tools trace calls and show cost per trace, model or user, which is what you want for debugging.
tokensplit answers a different question: of that cost, how much was agents coordinating rather than
working, including the cost of re-reading old coordination text. They work together: if your framework
exports OpenTelemetry GenAI traces, the same traces can feed both.

**4. Do I need Isomux?**
No. It started as a profiler for an Isomux office, but it also reads plain Claude Code sessions
(`--claude-code`), Codex CLI (`--codex`) and OpenCode (`--opencode`) sessions (both experimental),
OpenAI Agents SDK traces and OpenTelemetry GenAI traces; `tokensplit record --
<command>` collects the traces for you (your app still needs OpenTelemetry instrumentation, such as
`opentelemetry-instrument`). From traces, fewer buckets
are measured: coordination where the framework marks hand-offs, and no carry, base overhead, waste or
stall.

**5. What do the dollars mean? I'm on a subscription.**
Tokens times list API prices from a dated table in the repo, matching Claude Code's own cost for the
same calls. For a subscription they are what the same tokens would cost on the API, not what you pay;
the percentages are the useful part. The table covers most Claude, OpenAI and Gemini models; any other model
counts tokens but no dollars until you add prices with `--prices FILE`.
