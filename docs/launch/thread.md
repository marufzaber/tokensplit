# Launch thread (3 posts)

Numbers are from `tokensplit demo` (synthetic). Attach `docs/images/demo.png` to the first post.

**1/3**
Multi-agent setups cost more, and most cost tools only say how much each agent spent.

tokensplit says what it was spent on: real work, or agents briefing each other, asking for status and
handing off. Open source, runs locally.

github.com/marufzaber/tokensplit

**2/3**
It reads the logs your agents already write (Claude Code, OpenAI Agents SDK, OpenTelemetry traces,
Isomux) and puts every model call in one of seven buckets with fixed rules, no AI judge.

The hidden one: "coordination carry", old messages re-read on every later call.

**3/3**
In the demo (a made-up team), 25% of spend is coordination and 83% happens in turns started by
another agent, not a human.

Try it with no data:
pipx install git+https://github.com/marufzaber/tokensplit
tokensplit demo

Feedback welcome.
