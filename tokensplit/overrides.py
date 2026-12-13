# SPDX-License-Identifier: Apache-2.0
"""User overrides: relabel office API routes, tools or whole agents from a config file.

tokensplit.toml (Python 3.11+) or tokensplit.json, same structure:

    [routes]                      # office API path prefix (after localhost:4000), or host:port/path
    "/api/tasks" = "work"         # work | coordination | monitoring
    "localhost:8080/api/sync" = "coordination"

    [tools]                       # tool name, or a glob
    "mcp__slack__*" = "coordination"   # work | coordination | monitoring | neutral

    [agents]                      # agent name or agent id: all of its spend goes to one bucket
    "Lead Bot" = "coordination"   # any report bucket

The same file can hold a [budget] section for `tokensplit check` (budget.py).

User rules win over the built-in rules.
"""
import collections, fnmatch, json, os, re

from .attribute import BUCKETS

ROUTE_LABELS = ("work", "coordination", "monitoring")
TOOL_LABELS = ("work", "coordination", "monitoring", "neutral")
AGENT_BUCKETS = tuple(BUCKETS)
DEFAULT_NAMES = ("tokensplit.toml", "tokensplit.json")


class ConfigError(ValueError):
    pass


def _route_regex(route):
    target = ("localhost:4000" + route) if route.startswith("/") else route
    return re.compile(re.escape(target) + r"(?![\w-])")


class Overrides:
    def __init__(self, routes=None, tools=None, agents=None, source=None):
        self.source = source
        self.routes = [(r, lab, _route_regex(r)) for r, lab in
                       sorted((routes or {}).items(), key=lambda kv: -len(kv[0]))]
        self.tools = dict(tools or {})
        self.agents = dict(agents or {})
        self.hits = collections.Counter()

    def __len__(self):
        return len(self.routes) + len(self.tools) + len(self.agents)

    def tool_rule(self, name):
        """(rule key, label) for a tool name, exact names before globs, or None."""
        if name in self.tools:
            return name, self.tools[name]
        for pat, lab in self.tools.items():
            if fnmatch.fnmatchcase(name, pat):
                return pat, lab
        return None

    def strip_routes(self, cmd):
        """Remove user routes from a shell command. Returns (rest, {label}, [route])."""
        labels, matched = set(), []
        for route, lab, rx in self.routes:
            cmd, n = rx.subn(" ", cmd)
            if n:
                labels.add(lab)
                matched.append(route)
        return cmd, labels, matched

    def agent_bucket(self, name, aid=None):
        """(rule key, bucket) for an agent, by name first, then id, or None."""
        for key in (name, aid):
            if key and key in self.agents:
                return key, self.agents[key]
        return None

    def matched_rules(self, tool):
        """Rule keys that apply to one tool_use block (for hit counts)."""
        name = tool.get("name", "")
        r = self.tool_rule(name)
        if r:
            return ["tools:" + r[0]]
        if name == "Bash" and self.routes:
            cmd = (tool.get("input") or {}).get("command", "")
            return ["routes:" + route for route in self.strip_routes(cmd)[2]]
        return []

    def summary(self):
        rules = ([("routes", r, lab) for r, lab, _ in self.routes] + [("tools", t, lab) for t, lab in self.tools.items()]
                 + [("agents", a, b) for a, b in self.agents.items()])
        return {"source": self.source, "count": len(self),
                "rules": [{"kind": k, "match": m, "label": lab, "hits": self.hits.get(f"{k}:{m}", 0)}
                          for k, m, lab in rules]}


def _check(section, data, allowed):
    if not isinstance(data, dict):
        raise ConfigError(f"[{section}] must be a table of \"match\" = \"label\"")
    for k, v in data.items():
        if not isinstance(k, str) or not k:
            raise ConfigError(f"[{section}]: empty or non-string key {k!r}")
        if v not in allowed:
            raise ConfigError(f"[{section}] {k!r} = {v!r}: label must be one of {', '.join(allowed)}")
    return data


def parse(data, source=None):
    if not isinstance(data, dict):
        raise ConfigError("config must be a table/object with routes, tools and/or agents")
    unknown = set(data) - {"routes", "tools", "agents", "budget"}  # [budget] is read by budget.py (#88)
    if unknown:
        raise ConfigError(f"unknown section(s): {', '.join(sorted(unknown))} (expected routes, tools, agents, budget)")
    routes = _check("routes", data.get("routes", {}), ROUTE_LABELS)
    for r in routes:
        if not r.startswith("/") and "/" not in r:
            raise ConfigError(f"[routes] {r!r}: use a path like \"/api/tasks\" or host:port/path")
    return Overrides(routes, _check("tools", data.get("tools", {}), TOOL_LABELS),
                     _check("agents", data.get("agents", {}), AGENT_BUCKETS), source)


def read(path):
    """The config file as a dict (TOML on Python 3.11+, or JSON)."""
    try:
        if path.endswith(".toml"):
            try:
                import tomllib
            except ImportError:
                raise ConfigError(f"{path}: TOML needs Python 3.11+; use a .json file with the same structure")
            with open(path, "rb") as fh:
                data = tomllib.load(fh)
        else:
            with open(path) as fh:
                data = json.load(fh)
    except ConfigError:
        raise
    except (OSError, ValueError) as e:
        raise ConfigError(f"{path}: {e}")
    return data


def load(path):
    data = read(path)
    try:
        return parse(data, source=os.path.basename(path))  # no local paths in the report
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}")


def find_default(directory="."):
    for name in DEFAULT_NAMES:
        p = os.path.join(directory, name)
        if os.path.isfile(p):
            return p
    return None
