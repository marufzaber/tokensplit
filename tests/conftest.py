# SPDX-License-Identifier: Apache-2.0
"""Test shim: the only place that knows where the code under test lives.

The tests use only `ts.<name>`; this maps those names to the tokensplit package.
"""
import io, json, os, sys, types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
OFFICE = os.path.join(FIXTURES, "office")
PROJECTS = os.path.join(OFFICE, "provider-homes", "p1", "claude", "projects")
SESSIONS = os.path.join(PROJECTS, "-home-fixture")
sys.path.insert(0, FIXTURES)
sys.path.insert(0, ROOT)

from tokensplit import attribute, carry, classify, cli, pricing, report_html, sources  # noqa: E402

# Office API as the fixtures assume it: Jack is live, Mary was killed, agent-300 is unknown.
FAKE_API = {
    "/agents?back=1": [{"id": "agent-100-aaaa", "name": "Worker A", "roomName": "Dev", "roomId": "r-1"},
                       {"name": "no id, ignored"}],
    # the shape the office API returns for removed agents: lastRoomName, not roomName (#21)
    "/agents?killed=1&limit=500": [{"id": "agent-200-bbbb", "name": "Worker B", "lastRoomName": "Dev",
                                    "lastRoomId": "r-1", "killedAt": 1764579600000}],
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(routes, seen=None):
    def urlopen(req, timeout=None):
        path = req.full_url.replace("http://localhost:4000", "")
        if seen is not None:
            seen.append((path, req.get_header("Authorization")))
        if path not in routes:
            raise OSError("no route " + path)
        return FakeResponse(json.dumps(routes[path]).encode())
    return urlopen


def run_profile(monkeypatch, out, days=100000, routes=FAKE_API, office=OFFICE, args=()):
    """`tokensplit report --days N --json out [args]` on a fixture office (no --days with --since).

    Overrides are never auto-discovered from the cwd: pass `args=["--config", path]` to use one."""
    projects = os.path.join(office, "provider-homes", "p1", "claude", "projects")
    monkeypatch.setattr(attribute, "claude_projects", lambda home=None: [projects])
    monkeypatch.setattr(attribute, "isomux_logs", lambda home=None: os.path.join(office, "logs"))
    monkeypatch.setattr(sources.urllib.request, "urlopen", fake_urlopen(routes))
    monkeypatch.setenv("ISOMUX_AGENT_TOKEN", "test-token")
    if "--config" not in args:
        args = ["--no-config", *args]
    if "--scope" not in args:
        args = ["--scope", "all", *args]  # the pinned numbers cover every fixture session
    window = [] if "--since" in args else ["--days", str(days)]
    cli.main(["report", *window, "--json", str(out), "--out", "", *args])
    with open(out) as fh:
        return json.load(fh)


# Patch points for tests: `urllib` (office API calls) and `ISOMUX_LOGS` (read by ts.session_map).
MODULE = types.SimpleNamespace(urllib=sources.urllib, ISOMUX_LOGS=sources.isomux_logs())

TS = types.SimpleNamespace(
    BUCKETS=attribute.BUCKETS,
    PRICES=pricing.PRICES,
    cost=pricing.cost,
    pricing=pricing,                    # price table loading, overrides and per-call cost (#6)
    carry=carry,                        # characters-to-tokens calibration for carry (#8)
    text_of=sources.text_of,
    classify_prompt=classify.classify_prompt,
    classify_tool=classify.classify_tool,
    parse_session=attribute.parse_session,
    load_agents=sources.load_agents,
    session_map=lambda agents: sources.session_map(agents, MODULE.ISOMUX_LOGS),
    module=MODULE,                      # for monkeypatching urlopen / paths
    run_profile=run_profile,            # (monkeypatch, out_path, days=...) -> report dict
    render=lambda src, dst: report_html.render_file(str(src), str(dst)),
)


@pytest.fixture(autouse=True)
def no_claude_config_dir(monkeypatch):
    """Tests set HOME for Claude Code's folder; a CLAUDE_CONFIG_DIR from the shell (Claude Code sets
    it for its agents) would point elsewhere."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


@pytest.fixture(autouse=True)
def no_real_office_sources(monkeypatch):
    """The office report also reads Codex homes and OpenCode databases under ~/.isomux; a test that
    gives no home must not read this machine's own (tests that want them pass home=)."""
    from tokensplit import codex, opencode
    real_homes, real_dbs = codex.office_homes, opencode.office_dbs
    monkeypatch.setattr(codex, "office_homes", lambda home=None: real_homes(home) if home else [])
    monkeypatch.setattr(opencode, "office_dbs", lambda home=None: real_dbs(home) if home else [])
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)


@pytest.fixture(autouse=True)
def builtin_prices():
    """Every test starts and ends with the built-in price table."""
    pricing.set_prices(pricing.load_prices())
    yield
    pricing.set_prices(pricing.load_prices())


@pytest.fixture
def ts():
    return TS


def session(name):
    return os.path.join(SESSIONS, name + ".jsonl")


def records(name, since_ms=0):
    return list(TS.parse_session(session(name), since_ms, "/subagents/" in name))
