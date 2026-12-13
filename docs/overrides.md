# Overrides: your own labeling rules

Put a `tokensplit.toml` (Python 3.11+) or `tokensplit.json` in the working directory, or pass
`--config FILE`. Your rules win over the built-in ones, and the report shows "N overrides applied" with
a match count per rule (matches are tool calls for routes and tools, and model calls for agents).
`--no-config` skips the file.

    [routes]                              # office API path prefix, or host:port/path
    "/api/tasks" = "work"                 # work | coordination | monitoring
    "localhost:8080/api/sync" = "coordination"

    [tools]                               # tool name or glob
    "mcp__slack__*" = "coordination"      # work | coordination | monitoring | neutral

    [agents]                              # agent name or id: all its spend goes to one bucket
    "Lead Bot" = "coordination"

The JSON form has the same structure: `{"routes": {"/api/tasks": "work"}, ...}`.

The same file can also hold a `[budget]` section with spend and coordination limits for
`tokensplit check`: see [budgets.md](budgets.md).
