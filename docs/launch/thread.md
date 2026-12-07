# Launch thread (3 posts)

Numbers are from `tokensplit demo` (synthetic). Attach `docs/images/demo.png` to the first post.
Install line: the README's on launch day (see show-hn.md).
Before posting, re-run `tokensplit demo` and `tokensplit summary` on the released version: post 3/3 quotes
the coordination share and the share of spend in agent-started turns, and they move when rules or prices change.

**1/3**
Multi-agent setups cost more, and most cost tools only say how much each agent spent.

tokensplit says what it was spent on: real work, or agents briefing each other, asking for status and
handing off. Open source, runs locally.

github.com/marufzaber/tokensplit

**2/3**
It reads Claude Code, OpenAI Agents SDK, OpenTelemetry and Isomux logs and sorts every model call into
seven buckets with fixed rules, no AI judge. For traces: tokensplit record -- <your command>

The hidden one: "coordination carry", old messages re-read on every later call.

**3/3**
In the demo (a made-up team), 27% of spend is coordination and 81% happens in turns started by
another agent, not a human.

Try it with no data:
pipx install tokensplit-cli
tokensplit demo

Feedback welcome.
