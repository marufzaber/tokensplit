# SPDX-License-Identifier: Apache-2.0
"""tokensplit command line."""
import argparse, json, os, sys
from datetime import datetime, timedelta, timezone

from . import __version__, claude_code, openai_agents, otel, overrides as overrides_mod, pricing, skillfile
from .attribute import SCOPES, ScopeError, build_report, write_json
from .compare import compare, to_text
from .report_html import render_file, write_html
from .summary import summary_lines
from .words import plural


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


from .doctor import source_lines  # noqa: E402  (one list of sources for report and doctor)

NO_SOURCE = ("no agent logs found here. tokensplit reads:\n" + "\n".join(source_lines("report")) +
             "\nTo find and check your data: tokensplit doctor")


def default_source(home=None):
    """What `report` reads when no source flag is given (#67): "isomux" when this machine has an
    Isomux office, else "claude_code" when Claude Code has written sessions, else None."""
    from . import attribute  # the office report's own lookups, so both agree on where the office is
    if attribute.claude_projects(home) or os.path.isdir(attribute.isomux_logs(home)):
        return "isomux"
    claude_dir = os.path.join(home, ".claude") if home else claude_code.default_dir()
    if os.path.isdir(os.path.join(claude_dir, "projects")):
        return "claude_code"
    return None


def cmd_report(a, ap):
    days, since, until, label = window(a, ap)
    overrides = load_overrides(a)  # before looking for data, so a bad config is reported either way
    if a.scope is not None and (a.otel or a.openai_agents or a.claude_code):
        ap.error("--scope applies to an Isomux office only; leave it out with --claude-code, --otel or "
                 "--openai-agents")
    if not (a.otel or a.openai_agents or a.claude_code):
        source = default_source()
        if source is None:
            print("tokensplit report: " + NO_SOURCE, file=sys.stderr)
            raise SystemExit(2)
        if source == "claude_code":
            if a.scope is not None:
                ap.error("--scope applies to an Isomux office, and there is none here; for Claude Code "
                         "sessions, leave it out")
            print(f"tokensplit: reading Claude Code sessions in {claude_code.default_dir()} "
                  "(the same as --claude-code)", file=sys.stderr)
            a.claude_code = True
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
                                            label=label, overrides=overrides, jobs=a.jobs, **fmt)
        elif a.claude_code:
            claude_dir = claude_code.default_dir() if a.claude_code is True else a.claude_code
            if not os.path.isdir(os.path.join(claude_dir, "projects")):
                ap.error(f"{claude_dir}: no Claude Code projects folder ({os.path.join(claude_dir, 'projects')})")
            report = claude_code.build_report(claude_dir=claude_dir, days=days, since=since, until=until,
                                              label=label, overrides=overrides, jobs=a.jobs)
        else:
            report = build_report(days=days, since=since, until=until, label=label, overrides=overrides,
                                  scope=a.scope or "mine", jobs=a.jobs)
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


def cmd_record(a, ap):
    from . import record
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("record needs a command: tokensplit record -- python run_agents.py")
    out_dir = a.out_dir or os.path.join(os.path.expanduser("~/tokensplit-reports"),
                                        "record-" + datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ"))
    os.makedirs(out_dir, exist_ok=True)
    trace_path = os.path.join(out_dir, "traces.jsonl")
    overrides = load_overrides(a)  # read before the run, so a bad config fails fast
    prices = pricing.load_prices(a.prices)
    receiver = record.Receiver(trace_path).start()
    env = record.child_env(receiver.endpoint, a.protocol)
    print(f"tokensplit record: receiving OpenTelemetry traces at {receiver.endpoint} ({a.protocol})",
          file=sys.stderr)
    try:
        code = record.run_child(cmd, env)
        record.wait_for_flush(receiver, a.wait)
    finally:
        receiver.stop()
    note = (f", kept only the attributes tokensplit reads ({plural(receiver.dropped_attributes, 'other')} not written)"
            if receiver.dropped_attributes else "")
    print(f"tokensplit record: {plural(receiver.spans, 'span')} in {plural(receiver.requests, 'export')}{note} -> {trace_path}",
          file=sys.stderr)
    if not receiver.spans:
        print("tokensplit record: no spans. " + record.no_spans_advice(receiver, env), file=sys.stderr)
        raise SystemExit(code or 1)
    previous = pricing.active_prices()
    pricing.set_prices(prices)
    try:
        report = otel.build_report_otel([trace_path], overrides=overrides)
    finally:
        pricing.set_prices(previous)
    report = json.loads(json.dumps(report, default=list))
    json_path, html_path = os.path.join(out_dir, "report.json"), os.path.join(out_dir, "report.html")
    write_json(report, json_path)
    write_html(report, html_path)
    print("wrote", html_path)
    print("wrote", json_path)
    if not report["groups"]["office"]["calls"]:
        from .doctor import GUIDE
        print("tokensplit record: the spans hold no GenAI model calls (gen_ai.operation.name = chat, ...): "
              f"add a GenAI instrumentation for your framework ({GUIDE}).", file=sys.stderr)
        raise SystemExit(code or 1)
    sys.stdout.write("\n".join(summary_lines(report, _findings_fn())) + "\n")
    if code:
        raise SystemExit(code)


def cmd_watch(a, ap):
    """Redraw a live view of the last --minutes every --every seconds (#87)."""
    import time
    from . import live
    if a.minutes < 1 or a.every < 1:
        ap.error("--minutes and --every must be at least 1")
    overrides = load_overrides(a)
    source = "claude_code" if a.claude_code else default_source()
    if source is None:
        print("tokensplit watch: " + NO_SOURCE, file=sys.stderr)
        raise SystemExit(2)
    if a.scope is not None and source != "isomux":
        ap.error("--scope applies to an Isomux office only")
    claude_dir = a.claude_code if isinstance(a.claude_code, str) else None
    if source == "claude_code":
        d = claude_dir or claude_code.default_dir()
        if not os.path.isdir(os.path.join(d, "projects")):
            ap.error(f"{d}: no Claude Code projects folder ({os.path.join(d, 'projects')})")
    # --now (hidden, for tests and QA): a fixed end of the window, to compare with report --until
    now_ms = int(parse_time(a.now).timestamp() * 1000) if a.now else None
    previous = pricing.active_prices()
    pricing.set_prices(pricing.load_prices(a.prices))
    w = live.Watch(source, minutes=a.minutes, claude_dir=claude_dir, scope=a.scope or "mine", overrides=overrides)
    tty = sys.stdout.isatty() and not a.once
    try:
        n = w.discover(now_ms)
        if n:  # the first frame reads each session's whole history, which can take a while
            print(f"tokensplit watch: reading {plural(n, 'session')} from the last {a.minutes} min...",
                  file=sys.stdout if tty else sys.stderr, flush=True)
        while True:
            fr = w.tick(now_ms)
            text = live.frame_text(fr)
            print(("\x1b[H\x1b[2J" + text) if tty else text, flush=True)
            if a.html:
                live.write_html(fr, a.every, a.html)
            if a.once:
                return
            if not tty:
                print(flush=True)
            time.sleep(a.every)
    except KeyboardInterrupt:
        print()
    finally:
        pricing.set_prices(previous)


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


def cmd_prices(a, ap):
    t = pricing.template(a.models)
    sys.stdout.write(json.dumps(t, indent=1) + "\n")
    unknown = [m for m in a.models if pricing.model_prices(m, pricing.load_prices()) is None]
    known = [m for m in a.models if m not in unknown]
    if known:
        print(f"tokensplit prices: built-in rates filled in for {', '.join(known)}", file=sys.stderr)
    if unknown:
        print(f"tokensplit prices: fill in each rate for {', '.join(unknown)} (USD per million tokens, from your "
              "provider's price page) and the date, then: tokensplit report ... --prices FILE", file=sys.stderr)


def cmd_demo(a, ap):
    from .demo import build_demo_report
    report = json.loads(json.dumps(build_demo_report(), default=list))
    if a.json:
        write_json(report, a.json)
        print("wrote", a.json)
    write_html(report, a.out)
    print("wrote", a.out, "(a synthetic demo with made-up agents; for your own data, run `tokensplit doctor`, "
          "which finds it and says which command to run)")


def cmd_doctor(a, ap):
    from .doctor import run
    result = run(a.path, otel_paths=a.otel, openai_paths=a.openai_agents,
                 claude_dir=(claude_code.default_dir() if a.claude_code is True else a.claude_code),
                 isomux_home=(os.path.expanduser("~") if a.isomux is True else a.isomux))
    sys.stdout.write(result.text())
    if result.failed:
        raise SystemExit(1)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="tokensplit", description="Split what AI agents spend into work vs "
                                 "coordination, from Claude Code sessions, an Isomux office, OpenAI Agents SDK "
                                 "exports or OpenTelemetry traces. Read-only.")
    ap.add_argument("--version", action="version", version=f"tokensplit {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="read agent logs and write an HTML (and optionally JSON) report",
                       description="Without a source flag: the Isomux office on this machine if there is one, "
                                   "else Claude Code sessions in ~/.claude.")
    r.add_argument("--days", type=int, help="look back this many days (default 14)")
    r.add_argument("--since", help="start of the window: YYYY-MM-DD or ISO time, UTC unless a zone is given")
    r.add_argument("--until", help="end of the window (default now); a bare date includes that whole day")
    r.add_argument("--out", default="report.html", help="HTML output path (default report.html; '' to skip)")
    r.add_argument("--json", help="also write the raw report JSON here")
    r.add_argument("--config", help="overrides file (.toml on Python 3.11+, or .json); default: "
                   "tokensplit.toml or tokensplit.json in the current directory, if present")
    r.add_argument("--no-config", action="store_true", help="do not look for an overrides file")
    r.add_argument("--otel", action="append", metavar="PATH",
                   help="read OpenTelemetry GenAI traces (OTLP/JSON file or folder); repeatable. Without --days/--since/--until every span counts")
    r.add_argument("--openai-agents", action="append", metavar="PATH",
                   help="read OpenAI Agents SDK trace exports (JSON lines of Trace/Span.export(), see "
                        "examples/openai_agents_jsonl.py); same rules and window defaults as --otel")
    r.add_argument("--claude-code", nargs="?", const=True, metavar="DIR",
                   help="read Claude Code sessions and sub-agents under DIR (default ~/.claude); "
                        "--scope does not apply")
    r.add_argument("--scope", choices=SCOPES,
                   help="Isomux office only. mine (default): only agents the office API shows for your token; "
                        "other sessions are skipped unread. all: every transcript on this machine (office owners)")
    r.add_argument("--jobs", type=int, metavar="N",
                   help="worker processes for reading files (default: the number of CPUs, at most 8; 1: none)")
    r.add_argument("--prices", help="JSON price file laid over the built-in prices (`tokensplit prices MODEL` "
                   "writes one to fill in); models it lists replace the built-in ones")
    r.set_defaults(func=cmd_report)
    rc = sub.add_parser("record", help="run a command with a built-in OpenTelemetry receiver, then report on "
                        "its traces: tokensplit record -- python run_agents.py")
    rc.add_argument("--out-dir", help="folder for traces.jsonl, report.html and report.json "
                    "(default ~/tokensplit-reports/record-<UTC time>/)")
    rc.add_argument("--protocol", choices=("http/protobuf", "http/json"), default="http/protobuf",
                    help="OTEL_EXPORTER_OTLP_PROTOCOL for the command (default http/protobuf, which every "
                         "OTLP/HTTP SDK speaks); the receiver accepts both")
    rc.add_argument("--wait", type=float, default=1.0, metavar="SECONDS",
                    help="after the command exits, keep receiving this long for late exports (default 1)")
    rc.add_argument("--config", help="overrides file, as for report")
    rc.add_argument("--no-config", action="store_true", help="do not look for an overrides file")
    rc.add_argument("--prices", help="JSON price file laid over the built-in prices, as for report")
    rc.add_argument("command", nargs=argparse.REMAINDER, help="the command to run, after --")
    rc.set_defaults(func=cmd_record)
    wt = sub.add_parser("watch", help="live view of the last hour: spend, work vs coordination and state per "
                        "agent, redrawn every 30 seconds",
                        description="Without --claude-code: the Isomux office on this machine if there is one, "
                                    "else Claude Code sessions in ~/.claude. Ctrl-C to stop.")
    wt.add_argument("--minutes", type=int, default=60, help="window: the last N minutes (default 60)")
    wt.add_argument("--every", type=int, default=30, metavar="SECONDS", help="redraw interval (default 30)")
    wt.add_argument("--html", metavar="PATH", help="also write a page that reloads itself, for a browser tab")
    wt.add_argument("--once", action="store_true", help="print one frame and exit")
    wt.add_argument("--claude-code", nargs="?", const=True, metavar="DIR",
                    help="read Claude Code sessions under DIR (default ~/.claude), as for report")
    wt.add_argument("--scope", choices=SCOPES, help="Isomux office only, as for report (default mine)")
    wt.add_argument("--config", help="overrides file, as for report")
    wt.add_argument("--no-config", action="store_true", help="do not look for an overrides file")
    wt.add_argument("--prices", help="JSON price file laid over the built-in prices, as for report")
    wt.add_argument("--now", help=argparse.SUPPRESS)  # fixed end of the window (tests, QA)
    wt.set_defaults(func=cmd_watch)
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
    pr = sub.add_parser("prices", help="print a price file for --prices: the models you name with rates to fill "
                        "in (tokensplit prices llama-4-maverick > my-prices.json), or the built-in table")
    pr.add_argument("models", nargs="*", metavar="MODEL", help="model ids, as the report or doctor names them")
    pr.set_defaults(func=cmd_prices)
    dm = sub.add_parser("demo", help="write a sample report from a synthetic multi-agent week (no office needed)")
    dm.add_argument("--out", default="tokensplit-demo.html", help="HTML output path (default tokensplit-demo.html)")
    dm.add_argument("--json", help="also write the demo report JSON here")
    dm.set_defaults(func=cmd_demo)
    dr = sub.add_parser("doctor", help="check an input before reporting on it, and say how to fix what is missing")
    dr.add_argument("path", nargs="?", help="a file or folder to recognize (default: the Isomux office on this machine if there is one, else ~/.claude)")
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
