# SPDX-License-Identifier: Apache-2.0
"""Tests for user overrides (issue #9)."""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tokensplit import attribute, cli, overrides, report_html  # noqa: E402
from tokensplit.classify import classify_tool  # noqa: E402

FIXTURE_HOME = os.path.join(HERE, "fixtures", "home")
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def bash(cmd, ov):
    return classify_tool({"name": "Bash", "input": {"command": cmd}}, ov)


def report(ov, days=14):
    return attribute.build_report(days=days, home=FIXTURE_HOME, agents={}, now=NOW, overrides=ov)


def total(r, key="office"):
    return sum(r["groups"][key]["cost"].values())


class Parse(unittest.TestCase):
    def test_errors(self):
        bad = [
            [],
            {"route": {}},
            {"routes": {"/api/tasks": "waste"}},
            {"routes": {"tasks": "work"}},
            {"routes": ["/api/tasks"]},
            {"tools": {"Read": "stall"}},
            {"agents": {"X": "nonsense"}},
            {"agents": {"": "work"}},
        ]
        for data in bad:
            with self.assertRaises(overrides.ConfigError, msg=data):
                overrides.parse(data)

    def test_count(self):
        ov = overrides.parse({"routes": {"/api/tasks": "work"}, "tools": {"A": "work", "B*": "neutral"},
                              "agents": {"X": "stall"}})
        self.assertEqual(len(ov), 4)

    def test_load_json_and_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "tokensplit.json")
            with open(p, "w") as fh:
                json.dump({"tools": {"Read": "neutral"}}, fh)
            self.assertEqual(overrides.load(p).tools, {"Read": "neutral"})
            self.assertEqual(overrides.find_default(d), p)
            with open(p, "w") as fh:
                fh.write("{not json")
            with self.assertRaises(overrides.ConfigError):
                overrides.load(p)
            with self.assertRaises(overrides.ConfigError):
                overrides.load(os.path.join(d, "missing.json"))

    @unittest.skipIf(sys.version_info < (3, 11), "tomllib needs Python 3.11+")
    def test_load_toml(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "tokensplit.toml")
            with open(p, "w") as fh:
                fh.write('[routes]\n"/api/tasks" = "work"\n[agents]\n"Lead Bot" = "coordination"\n')
            ov = overrides.load(p)
            self.assertEqual(ov.agents, {"Lead Bot": "coordination"})
            self.assertEqual(overrides.find_default(d), p)  # .toml wins over .json


class Routes(unittest.TestCase):
    def test_office_route_to_work(self):
        ov = overrides.parse({"routes": {"/api/tasks": "work"}})
        self.assertEqual(bash("curl -s localhost:4000/api/tasks -X PATCH", None), "coordination")
        self.assertEqual(bash("curl -s localhost:4000/api/tasks -X PATCH", ov), "work")
        self.assertEqual(bash("curl -s localhost:4000/api/tasks/12?x=1", ov), "work")
        self.assertEqual(bash('curl -s "localhost:4000/api/tasks"', ov), "work")
        # only whole path segments match
        self.assertEqual(bash("curl -s localhost:4000/api/tasks-archive", ov), "coordination")
        # another office call in the same command is still coordination: half/half
        self.assertEqual(bash("curl localhost:4000/api/tasks; curl localhost:4000/api/asks", ov), "mixed")

    def test_custom_route_to_coordination(self):
        ov = overrides.parse({"routes": {"localhost:8080/api/sync": "coordination"}})
        self.assertEqual(bash("curl localhost:8080/api/sync", None), "work")
        self.assertEqual(bash("curl localhost:8080/api/sync", ov), "coordination")
        self.assertEqual(bash("curl localhost:8080/api/sync && git push", ov), "mixed")

    def test_route_to_monitoring(self):
        ov = overrides.parse({"routes": {"/api/health": "monitoring"}})
        self.assertEqual(bash("curl localhost:4000/api/health", ov), "monitoring")
        self.assertEqual(bash("curl localhost:4000/api/health; curl localhost:4000/api/tasks", ov), "coordination")

    def test_longest_route_wins(self):
        ov = overrides.parse({"routes": {"/api/agents": "work", "/api/agents/x/messages": "coordination"}})
        self.assertEqual(bash("curl localhost:4000/api/agents/x/messages", ov), "coordination")
        self.assertEqual(bash("curl localhost:4000/api/agents/x", ov), "work")

    def test_no_overrides_is_unchanged(self):
        ov = overrides.parse({})
        for cmd in ("git status", "curl localhost:4000/api/tasks", "curl localhost:4000/api/tasks; git push",
                    "curl localhost:4000/api/usage"):
            self.assertEqual(bash(cmd, ov), bash(cmd, None), cmd)


class Tools(unittest.TestCase):
    def test_tool_rules(self):
        ov = overrides.parse({"tools": {"mcp__slack__*": "coordination", "Read": "neutral", "Bash": "work"}})
        self.assertEqual(classify_tool({"name": "mcp__slack__post"}, ov), "coordination")
        self.assertEqual(classify_tool({"name": "mcp__drive__read"}, ov), "work")
        self.assertEqual(classify_tool({"name": "Read"}, ov), "neutral")
        self.assertEqual(bash("curl localhost:4000/api/tasks", ov), "work")


class Report(unittest.TestCase):
    def test_route_override_moves_cost_and_keeps_total(self):
        base = report(None)
        r = report(overrides.parse({"routes": {"/api/tasks": "work"}}))
        self.assertAlmostEqual(total(r), total(base), places=9)
        self.assertLess(r["groups"]["office"]["cost"]["coordination"], base["groups"]["office"]["cost"]["coordination"])
        self.assertEqual(r["overrides"]["rules"], [{"kind": "routes", "match": "/api/tasks", "label": "work", "hits": 2}])

    def test_agent_override(self):
        r = report(overrides.parse({"agents": {"Worker": "coordination", "agent-nobody": "work"}}))
        w = r["groups"]["agent:Worker | ?"]
        self.assertAlmostEqual(w["cost"]["coordination"], sum(w["cost"].values()), places=12)
        hits = {x["match"]: x["hits"] for x in r["overrides"]["rules"]}
        self.assertEqual(hits, {"Worker": w["calls"], "agent-nobody": 0})

    def test_agent_override_by_id(self):
        r = report(overrides.parse({"agents": {"agent-lead": "stall"}}))
        lead = r["groups"]["agent:Lead | ?"]
        self.assertAlmostEqual(lead["cost"]["stall"], sum(lead["cost"].values()), places=12)

    def test_hits_only_count_calls_in_window(self):
        ov14 = overrides.parse({"tools": {"*": "work"}})
        ov3 = overrides.parse({"tools": {"*": "work"}})
        report(ov14, 14)
        report(ov3, 3)  # from 2026-12-02: drops the 9 tool calls made on 2026-12-01
        self.assertEqual(ov14.hits["tools:*"], 19)  # every tool call in the window, counted once
        self.assertEqual(ov3.hits["tools:*"], 10)

    def test_html_shows_overrides(self):
        r = json.loads(json.dumps(report(overrides.parse({"routes": {"/api/tasks": "work"}})), default=list))
        doc = report_html.render_html(r)
        self.assertIn("1 override applied", doc)
        self.assertIn("<code>/api/tasks</code> → work (2 matches)", doc)


class Cli(unittest.TestCase):
    def run_cli(self, d, *args):
        out = os.path.join(d, "r.json")
        with mock.patch.dict(os.environ, {"HOME": FIXTURE_HOME}), \
                mock.patch.object(attribute, "load_agents", lambda token: {}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            cli.main(["report", "--scope", "all", "--json", out, "--out", "", *args])
        with open(out) as fh:
            return json.load(fh), err.getvalue()

    def test_config_flag_and_auto_discovery(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "tokensplit.json")
            with open(p, "w") as fh:
                json.dump({"routes": {"/api/tasks": "work"}}, fh)
            r, err = self.run_cli(d, "--config", p)
            self.assertEqual(r["overrides"]["count"], 1)
            self.assertEqual(r["overrides"]["source"], "tokensplit.json")  # basename only, no local path
            self.assertIn("using 1 override(s)", err)
            cwd = os.getcwd()
            try:
                os.chdir(d)
                r, _ = self.run_cli(d)
            finally:
                os.chdir(cwd)
            self.assertEqual(r["overrides"]["source"], "tokensplit.json")
            try:
                os.chdir(d)
                r, _ = self.run_cli(d, "--no-config")
            finally:
                os.chdir(cwd)
            self.assertNotIn("overrides", r)

    def test_no_config_no_overrides_key(self):
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            try:
                os.chdir(d)
                r, _ = self.run_cli(d)
            finally:
                os.chdir(cwd)
            self.assertNotIn("overrides", r)

    def test_config_and_no_config_exits_2(self):
        with self.assertRaises(SystemExit) as cm, redirect_stderr(io.StringIO()):
            cli.main(["report", "--config", "x.json", "--no-config", "--out", ""])
        self.assertEqual(cm.exception.code, 2)

    def test_bad_config_exits_2(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.json")
            with open(p, "w") as fh:
                json.dump({"tools": {"Read": "stall"}}, fh)
            with self.assertRaises(SystemExit) as cm, redirect_stderr(io.StringIO()) as err:
                cli.main(["report", "--config", p, "--out", ""])
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("label must be one of", err.getvalue())


if __name__ == "__main__":
    unittest.main()
