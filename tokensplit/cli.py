# SPDX-License-Identifier: Apache-2.0
"""tokensplit command line."""
import argparse, json, os, sys
from datetime import datetime, timedelta, timezone

from . import __version__, claude_code, openai_agents, otel, overrides as overrides_mod, pricing, skillfile
from .attribute import SCOPES, ScopeError, build_report, write_json
from .compare import compare, to_text
from .report_html import render_file, write_html
from .summary import summary_lines


def load_overrides(a):
    if a.no_config:
        if a.config is not None:
            raise overrides_mod.ConfigError("use either --config or --no-config, not both")
        return None
    path = a.config if a.config is not None else overrides_mod.find_default(".")
    if not path:
        return None
    ov = overrides_mod.load(path)
    print(f"using {len(ov)} override(s) from {path}", file=sys.stderr)
    return ov


def parse_time(text, end_of_day=False):
    """A date (YYYY-MM-DD) or ISO date-time; UTC when no zone is given.
    With end_of_day, a bare date means the end of that day (so --until is inclusive of it)."""
    try:
        if len(text) == 10:
            d = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return d + timedelta(days=1) if end_of_day else d
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date or ISO time: {text!r} (expected e.g. 2026-11-30 or 2026-11-30T12:00)")
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def window(a, ap):
    """(days, since, until, label) from --days/--since/--until."""
    if a.since and a.days is not None:
        ap.error("use either --since or --days, not both")
    since = parse_time(a.since) if a.since else None
    until = parse_time(a.until, end_of_day=True) if a.until else None
    if since and until and since >= until:
        ap.error("--since must be before --until")
    days = 14 if a.days is None else a.days
    if since and until:
        label = a.since if a.since == a.until and len(a.since) == 10 else f"{a.since} to {a.until}"
    elif since:
        label = f"Since {a.since}"
    elif until:
        label = f"{days} days to {a.until}"
    else:
        label = None
    return days, since, until, label


def cmd_report(a, ap):
    days, since, until, label = window(a, ap)
    previous = pricing.active_prices()
    pricing.set_prices(pricing.load_prices(a.prices))
    try:
        if sum(map(bool, (a.otel, a.openai_agents, a.claude_code))) > 1:
            ap.error("use only one of --otel, --openai-agents and --claude-code")
        if a.otel or a.openai_agents:
            # trace files: no office API, no ~/.isomux. Without --days/--since/--until every span counts;
            # --until alone means the default 14 days before it, as for an office report.
            otel_days = a.days if a.days is not None or since else (days if until else None)
            fmt = {} if a.otel else {"loader": openai_agents.load_spans, "source": openai_agents.SOURCE}
            report = otel.build_report_otel(a.otel or a.openai_agents, days=otel_days, since=since, until=until,
                                            label=label, overrides=load_overrides(a), jobs=a.jobs, **fmt)
        elif a.claude_code:
            claude_dir = claude_code.default_dir() if a.claude_code is True else a.claude_code
            if not os.path.isdir(os.path.join(claude_dir, "projects")):
                ap.error(f"{claude_dir}: no Claude Code projects folder ({os.path.join(claude_dir, 'projects')})")
            report = claude_code.build_report(claude_dir=claude_dir, days=days, since=since, until=until,
                                              label=label, overrides=load_overrides(a), jobs=a.jobs)
        else:
            report = build_report(days=days, since=since, until=until, label=label, overrides=load_overrides(a),
                                  scope=a.scope, jobs=a.jobs)
    finally:
        pricing.set_prices(previous)
    # round-trip through JSON so the HTML is rendered from exactly what report.json holds
    report = json.loads(json.dumps(report, default=list))
    if a.json:
        write_json(report, a.json)
        print("wrote", a.json)
    if a.out:
        write_html(report, a.out)
        print("wrote", a.out)


def cmd_render(a, ap):
    render_file(a.src, a.dst)
    print("wrote", a.dst)


def _findings_fn():
    try:
        from .findings import RULES, findings  # the findings engine (issue #4)
    except ImportError:
        return None
    return lambda report: findings(report, top=len(RULES))  # every rule that fires, not just the top 5


def cmd_compare(a, ap):
    reports = []
    for path in (a.a, a.b):
        try:
            with open(path) as fh:
                reports.append(json.load(fh))
        except (OSError, ValueError) as e:
            ap.error(f"{path}: {e}")
    c = compare(*reports, findings_fn=_findings_fn())
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(c, fh, indent=1)
    sys.stdout.write(to_text(c))


def cmd_summary(a, ap):
    try:
        with open(a.src) as fh:
            report = json.load(fh)
    except (OSError, ValueError) as e:
        ap.error(f"{a.src}: {e}")
    sys.stdout.write("\n".join(summary_lines(report, _findings_fn())) + "\n")


def cmd_install_skill(a, ap):
    path, what = skillfile.install(a.dir, a.force)
    print({"installed": "installed", "replaced": "replaced", "unchanged": "already up to date:"}[what], path)


def cmd_demo(a, ap):
    from .demo import build_demo_report
    report = json.loads(json.dumps(build_demo_report(), default=list))
    if a.json:
        write_json(report, a.json)
        print("wrote", a.json)
    write_html(report, a.out)
    print("wrote", a.out, "(a synthetic demo with made-up agents; run `tokensplit report` for your own office)")


def cmd_doctor(a, ap):
    from .doctor import run
    result = run(a.path, otel_paths=a.otel, openai_paths=a.openai_agents,
                 claude_dir=(os.path.expanduser("~/.claude") if a.claude_code is True else a.claude_code),
                 isomux_home=(os.path.expanduser("~") if a.isomux is True else a.isomux))
    sys.stdout.write(result.text())
    if result.failed:
        raise SystemExit(1)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="tokensplit", description="Split an Isomux office's Claude Code spend "
                                 "into work vs coordination. Read-only on ~/.isomux.")
    ap.add_argument("--version", action="version", version=f"tokensplit {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="read transcripts and write an HTML (and optionally JSON) report")
    r.add_argument("--days", type=int, help="look back this many days (default 14)")
    r.add_argument("--since", help="start of the window: YYYY-MM-DD or ISO time, UTC unless a zone is given")
    r.add_argument("--until", help="end of the window (default now); a bare date includes that whole day")
    r.add_argument("--out", default="report.html", help="HTML output path (default report.html; '' to skip)")
    r.add_argument("--json", help="also write the raw report JSON here")
    r.add_argument("--config", help="overrides file (.toml on Python 3.11+, or .json); default: "
                   "tokensplit.toml or tokensplit.json in the current directory, if present")
    r.add_argument("--no-config", action="store_true", help="do not look for an overrides file")
    r.add_argument("--otel", action="append", metavar="PATH",
                   help="read OpenTelemetry GenAI traces (OTLP/JSON file or folder) instead of this Isomux "
                        "office; repeatable. Without --days/--since/--until every span counts")
    r.add_argument("--openai-agents", action="append", metavar="PATH",
                   help="read OpenAI Agents SDK trace exports (JSON lines of Trace/Span.export(), see "
                        "examples/openai_agents_jsonl.py); same rules and window defaults as --otel")
    r.add_argument("--claude-code", nargs="?", const=True, metavar="DIR",
                   help="read plain Claude Code sessions and sub-agents under DIR (default ~/.claude) instead "
                        "of this Isomux office; no office API, --scope does not apply")
    r.add_argument("--scope", choices=SCOPES, default="mine",
                   help="mine (default): only agents the office API shows for your token; other "
                        "sessions are skipped unread. all: every transcript on this machine (office owners)")
    r.add_argument("--jobs", type=int, metavar="N",
                   help="worker processes for reading files (default: the number of CPUs, at most 8; 1: none)")
    r.add_argument("--prices", help="JSON price file laid over the built-in prices (same shape as "
                   "tokensplit/prices.json); models it lists replace the built-in ones")
    r.set_defaults(func=cmd_report)
    d = sub.add_parser("render", help="render an existing report JSON to HTML")
    d.add_argument("src", nargs="?", default="report.json")
    d.add_argument("dst", nargs="?", default="report.html")
    d.set_defaults(func=cmd_render)
    c = sub.add_parser("compare", help="compare two report JSON files (A = before, B = after)")
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument("--json", help="also write the comparison as JSON here")
    c.set_defaults(func=cmd_compare)
    s = sub.add_parser("summary", help="print a five-line plain-text summary of a report JSON (for chat)")
    s.add_argument("src", nargs="?", default="report.json")
    s.set_defaults(func=cmd_summary)
    k = sub.add_parser("install-skill", help="copy the /tokensplit skill (SKILL.md) into a Claude skills folder")
    k.add_argument("--dir", help=f"skills folder (default {skillfile.DEFAULT_DIR}); the skill goes in <dir>/tokensplit/")
    k.add_argument("--force", action="store_true", help="replace an existing, different SKILL.md")
    k.set_defaults(func=cmd_install_skill)
    dm = sub.add_parser("demo", help="write a sample report from a synthetic multi-agent week (no office needed)")
    dm.add_argument("--out", default="tokensplit-demo.html", help="HTML output path (default tokensplit-demo.html)")
    dm.add_argument("--json", help="also write the demo report JSON here")
    dm.set_defaults(func=cmd_demo)
    dr = sub.add_parser("doctor", help="check an input before reporting on it, and say how to fix what is missing")
    dr.add_argument("path", nargs="?", help="a file or folder to recognize (default: this Isomux office, else ~/.claude)")
    dr.add_argument("--otel", action="append", metavar="PATH", help="check OpenTelemetry OTLP/JSON traces")
    dr.add_argument("--openai-agents", action="append", metavar="PATH", help="check an OpenAI Agents SDK export")
    dr.add_argument("--claude-code", nargs="?", const=True, metavar="DIR", help="check a Claude Code folder (~/.claude)")
    dr.add_argument("--isomux", nargs="?", const=True, metavar="HOME", help="check an Isomux office (home folder, default ~)")
    dr.set_defaults(func=cmd_doctor)
    a = ap.parse_args(argv)
    try:
        a.func(a, ap)
    except (argparse.ArgumentTypeError, overrides_mod.ConfigError, ScopeError, pricing.PricesError,
            otel.OtelError, skillfile.SkillError) as e:
        ap.error(str(e))


if __name__ == "__main__":
    main(sys.argv[1:])
