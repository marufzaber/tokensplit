# SPDX-License-Identifier: Apache-2.0
"""Tests for `tokensplit summary` and the /tokensplit skill file (issue #11)."""
import io, json, os, re, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from tokensplit import attribute, cli, summary  # noqa: E402

FIXTURE_HOME = os.path.join(HERE, "fixtures", "home")
SKILL = os.path.join(REPO, "skills", "tokensplit", "SKILL.md")
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def report(**kw):
    r = attribute.build_report(home=FIXTURE_HOME, agents={}, now=NOW, **kw)
    return json.loads(json.dumps(r, default=list))


class Summary(unittest.TestCase):
    def test_five_lines_with_findings(self):
        fs = [{"rule": "a", "text": "First thing."}, {"rule": "b", "text": "Second thing."}, {"rule": "c", "text": "x"}]
        lines = summary.summary_lines(report(days=7), lambda r: fs)
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[0].startswith("Last 7 days (to 2026-12-05): $"))
        self.assertIn("model calls", lines[0])
        self.assertTrue(lines[1].startswith("Coordination "))
        self.assertTrue(lines[2].startswith("Other: base overhead "))
        self.assertEqual(lines[3:], ["1. First thing.", "2. Second thing."])

    def test_percentages_match_report(self):
        r = report(days=7)
        c = r["groups"]["office"]["cost"]
        t = sum(c.values())
        line = summary.summary_lines(r)[1]
        self.assertIn(f"work {100 * c['work'] / t:.0f}%", line)
        self.assertIn(f"Coordination {100 * (c['coordination'] + c['coordination_carry']) / t:.0f}%", line)

    def test_few_or_no_findings(self):
        r = report(days=7)
        self.assertEqual(summary.summary_lines(r, lambda r: [{"rule": "a", "text": "Only one."}])[3:],
                         ["1. Only one.", "2. No other finding stands out."])
        self.assertEqual(summary.summary_lines(r)[3:],
                         ["1. No finding stands out in this period.", "2. No other finding stands out."])

    def test_empty_window_and_label(self):
        r = report(since=datetime(2026, 10, 1, tzinfo=timezone.utc), until=datetime(2026, 10, 2, tzinfo=timezone.utc),
                   label="2026-10-01")
        lines = summary.summary_lines(r, lambda r: self.fail("no findings for an empty window"))
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[0].startswith("2026-10-01: $0.00 at list API prices, 0 model calls"))
        self.assertEqual(lines[3], "1. No model calls in this period.")

    def test_real_findings_engine(self):
        lines = summary.summary_lines(report(days=7), cli._findings_fn())
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[3].startswith("1. ") and lines[4].startswith("2. "))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.json")
            with open(p, "w") as fh:
                json.dump(report(days=7), fh)
            with redirect_stdout(io.StringIO()) as out:
                cli.main(["summary", p])
        self.assertEqual(len(out.getvalue().splitlines()), 5)
        with self.assertRaises(SystemExit) as cm, redirect_stderr(io.StringIO()):
            cli.main(["summary", "/nonexistent/r.json"])
        self.assertEqual(cm.exception.code, 2)


class SkillFile(unittest.TestCase):
    def setUp(self):
        with open(SKILL) as fh:
            self.text = fh.read()

    def test_front_matter(self):
        m = re.match(r"---\n(.*?)\n---\n", self.text, re.S)
        self.assertIsNotNone(m, "SKILL.md needs closed YAML front matter")
        fields = dict(line.split(": ", 1) for line in m.group(1).splitlines())
        self.assertEqual(fields["name"], "tokensplit")
        self.assertTrue(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", fields["name"]))
        self.assertTrue(0 < len(fields["description"]) <= 1024)

    def test_commands_exist_in_the_cli(self):
        """Every `tokensplit <cmd> --flag` the skill tells an agent to run must parse."""
        uses = re.findall(r"(?:^[ \t]*|`)tokensplit (report|summary|watch) ([^`\n]*)", self.text, re.M)
        self.assertEqual({u[0] for u in uses}, {"report", "summary", "watch"})
        for cmd, rest in uses:
            args = [cmd] + re.findall(r'"[^"]*"|\S+', rest)
            args = [a.strip('"').replace("$OUT", "/tmp/x") for a in args]
            with mock.patch.object(cli, "cmd_report", lambda a, ap: None), \
                    mock.patch.object(cli, "cmd_summary", lambda a, ap: None), \
                    mock.patch.object(cli, "cmd_watch", lambda a, ap: None):
                cli.main(args)  # raises SystemExit on an unknown flag

    def test_now_argument_posts_one_watch_frame(self):
        """#95: `/tokensplit now` runs exactly `tokensplit watch --once` and posts it with the privacy line."""
        self.assertIn("If the only argument is `now`", self.text)
        live = self.text.split("## Live view (`/tokensplit now`)", 1)[1]
        self.assertIn("```\ntokensplit watch --once\n```", live)
        self.assertIn("share it only inside the office", live)
        self.assertIn("Do not write any file", live)
        from tokensplit import skillfile
        self.assertEqual(skillfile.skill_text(), self.text)  # install-skill ships this text

    def test_never_writes_under_isomux(self):
        self.assertIn("~/tokensplit-reports/", self.text)
        self.assertNotRegex(self.text, r"OUT=~/\.isomux")


if __name__ == "__main__":
    unittest.main()
