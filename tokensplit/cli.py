# SPDX-License-Identifier: Apache-2.0
"""tokensplit command line."""
import argparse, json, math, os, sys
from datetime import datetime, timedelta, timezone

from . import __version__, claude_code, codex, opencode, openai_agents, otel, overrides as overrides_mod, pricing, skillfile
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
    if not len(ov):  # e.g. a file with only a [budget] section
        return None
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
    Isomux office, else "claude_code" when Claude Code has written sessions, else "codex" when Codex
    has (#114), else "opencode" when OpenCode has a database (#118), else None."""
    from . import attribute  # the office report's own lookups, so both agree on where the office is
    if attribute.claude_projects(home) or os.path.isdir(attribute.isomux_logs(home)):
        return "isomux"
    claude_dir = os.path.join(home, ".claude") if home else claude_code.default_dir()
    if os.path.isdir(os.path.join(claude_dir, "projects")):
        return "claude_code"
    codex_dir = os.path.join(home, ".codex") if home else codex.default_dir()
    if os.path.isdir(os.path.join(codex_dir, "sessions")):
        return "codex"
    oc_dir = os.path.join(home, ".local", "share", "opencode") if home else opencode.default_dir()
    if opencode.find_dbs(oc_dir):
        return "opencode"
    return None


class NoSource(Exception):
    """No source flag and no logs where `report` looks by default."""


def build(a, ap, days, since, until, label, otel_days, overrides):
    """The report dict for the source flags in `a` (report and check share this)."""
    if a.scope is not None and (a.otel or a.openai_agents or a.claude_code or a.codex or a.opencode):
        ap.error("--scope applies to an Isomux office only; leave it out with --claude-code, --codex, --opencode, "
                 "--otel or --openai-agents")
    if not (a.otel or a.openai_agents or a.claude_code or a.codex or a.opencode):
        source = default_source()
        if source is None:
            raise NoSource()
        if source == "claude_code":
            if a.scope is not None:
                ap.error("--scope applies to an Isomux office, and there is none here; for Claude Code "
                         "sessions, leave it out")
            print(f"tokensplit: reading Claude Code sessions in {claude_code.default_dir()} "
                  "(the same as --claude-code)", file=sys.stderr)
            a.claude_code = True
        if source == "codex":
            if a.scope is not None:
                ap.error("--scope applies to an Isomux office, and there is none here; for Codex sessions, "
                         "leave it out")
            print(f"tokensplit: reading Codex sessions in {codex.default_dir()} (the same as --codex; "
                  "experimental)", file=sys.stderr)
            a.codex = True
        if source == "opencode":
            if a.scope is not None:
                ap.error("--scope applies to an Isomux office, and there is none here; for OpenCode sessions, "
                         "leave it out")
            print(f"tokensplit: reading OpenCode sessions in {opencode.default_dir()} (the same as --opencode; "
                  "experimental)", file=sys.stderr)
            a.opencode = True
    previous = pricing.active_prices()
    pricing.set_prices(pricing.load_prices(a.prices))
    try:
        if sum(map(bool, (a.otel, a.openai_agents, a.claude_code, a.codex, a.opencode))) > 1:
            ap.error("use only one of --otel, --openai-agents, --claude-code, --codex and --opencode")
        if a.opencode:
            oc_path = opencode.default_dir() if a.opencode is True else a.opencode
            if not opencode.find_dbs(oc_path):
                ap.error(f"{oc_path}: no OpenCode database (opencode*.db)")
            report = opencode.build_report(oc_path, days=days, since=since, until=until, label=label,
                                           overrides=overrides, jobs=a.jobs)
        elif a.codex:
            codex_dir = codex.default_dir() if a.codex is True else a.codex
            if not any(os.path.isdir(os.path.join(codex_dir, d)) for d in ("sessions", "archived_sessions")):
                ap.error(f"{codex_dir}: no Codex sessions folder ({os.path.join(codex_dir, 'sessions')})")
            report = codex.build_report(codex_dir=codex_dir, days=days, since=since, until=until, label=label,
                                        overrides=overrides, jobs=a.jobs)
        elif a.otel or a.openai_agents:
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
    return json.loads(json.dumps(report, default=list))


def cmd_report(a, ap):
    days, since, until, label = window(a, ap)
    overrides = load_overrides(a)  # before looking for data, so a bad config is reported either way
    # trace files: no office API, no ~/.isomux. Without --days/--since/--until every span counts;
    # --until alone means the default 14 days before it, as for an office report.
    otel_days = a.days if a.days is not None or since else (days if until else None)
    try:
        report = build(a, ap, days, since, until, label, otel_days, overrides)
    except NoSource:
        print("tokensplit report: " + NO_SOURCE, file=sys.stderr)
        raise SystemExit(2)
    if a.json:
        write_json(report, a.json)
        print("wrote", a.json)
    if a.out:
        write_html(report, a.out)
        print("wrote", a.out)


def config_path(a):
    if a.no_config:
        return None
    return a.config if a.config is not None else overrides_mod.find_default(".")


def check_stalls(a, source, overrides, now):
    """Stall results for check: the stalls in progress that `watch` lists, from the last hour."""
    from . import budget, live
    now_ms = int(now.timestamp() * 1000)
    previous = pricing.active_prices()
    pricing.set_prices(pricing.load_prices(a.prices))
    try:
        w = live.Watch(source, minutes=60, claude_dir=a.claude_code if isinstance(a.claude_code, str) else None,
                       scope=a.scope or "mine", overrides=overrides)
        frame = w.tick(now_ms)
    finally:
        pricing.set_prices(previous)
    return budget.stall_results(frame, now_ms)


def cmd_check(a, ap):
    """Budgets (#88). Returns the exit code: 0 all OK, 2 any OVER, 1 error."""
    from . import budget
    if a.hours <= 0:
        ap.error("--hours must be more than 0")
    if a.init and a.json:
        ap.error("--init prints a TOML section; leave out --json")
    path = config_path(a)
    overrides = load_overrides(a)
    limits = []
    if not a.init:
        if not path:
            print("tokensplit check: no tokensplit.toml or tokensplit.json here (or --config FILE). "
                  "`tokensplit check --init` prints a [budget] section from your last 7 days.", file=sys.stderr)
            return 1
        section = overrides_mod.read(path).get("budget")
        try:
            limits, opts = budget.parse(section), budget.options(section)
        except budget.BudgetError as e:
            raise overrides_mod.ConfigError(f"{path}: {e}")
        if section is None or not (limits or opts["stalls"]):
            print(f"tokensplit check: {path} has no [budget] section with a limit. `tokensplit check --init` "
                  "prints one from your last 7 days.", file=sys.stderr)
            return 1
    now = datetime.now(timezone.utc)
    if a.init:
        days = 7
        since, label = now - timedelta(days=days), "the last 7 days"
    else:
        days = max(1, math.ceil(a.hours / 24))
        since, label = now - timedelta(hours=a.hours), f"Last {budget._hours(a.hours)}"
    try:
        report = build(a, ap, days, since, None, label, None, overrides)
    except NoSource:
        print("tokensplit check: " + NO_SOURCE.replace("tokensplit report", "tokensplit check"), file=sys.stderr)
        return 1
    if a.init:
        sys.stdout.write(budget.init_text(report, days))
        return 0
    source = ("otel" if (a.otel or a.openai_agents) else "claude_code" if a.claude_code
              else "codex" if a.codex else "opencode" if a.opencode else "isomux")
    hour_report = None
    if any(kind == "hour_usd" for _, _, kind, _ in limits):
        hour_report = build(a, ap, 1, now - timedelta(hours=1), None, "Last hour", None, overrides)
    results, warnings = budget.evaluate(report, limits, a.hours, hour_report)
    if opts["stalls"]:
        if source == "otel":
            warnings.append("stalls in progress are not measured from traces")
        elif source == "codex":
            warnings.append("stalls in progress are not followed live for Codex sessions yet")
        elif source == "opencode":
            warnings.append("stalls in progress are not followed live for OpenCode sessions yet")
        else:
            results += check_stalls(a, source, overrides, now)
    if source == "isomux":
        from .sources import load_agents
        budget.add_ids(results, load_agents(os.environ.get("ISOMUX_AGENT_TOKEN", "")))
    code = budget.exit_code(results)
    if a.json:
        json.dump({"window": report.get("window"), "hours": a.hours, "config": os.path.basename(path),
                   "status": {0: "ok", 1: "unpriced", 2: "over"}[code], "results": results, "warnings": warnings},
                  sys.stdout, indent=1)
        sys.stdout.write("\n")
    else:
        for r in results:
            print(budget.line(r, a.hours))
    return code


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
    every = 30 if a.every is None else a.every
    if a.watch and (a.minutes < 1 or every < 1):
        ap.error("--minutes and --every must be at least 1")
    receiver = record.Receiver(trace_path).start()
    env = record.child_env(receiver.endpoint, a.protocol)
    print(f"tokensplit record: receiving OpenTelemetry traces at {receiver.endpoint} ({a.protocol})",
          file=sys.stderr)
    on_tick = _record_frames(a, trace_path, overrides, prices, every) if a.watch else None
    try:
        code = record.run_child(cmd, env, every=every if on_tick else None, on_tick=on_tick)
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


def _record_frames(a, trace_path, overrides, prices, every):
    """record --watch: a function that prints the live frame of the run so far to stderr (the command's
    stdout stays its own) and writes --html, or None when it would do nothing. The screen is never
    cleared: the command shares it. Frames go to stderr only when it is a terminal or --every was
    given, so a log file does not fill up with them."""
    from . import live
    show = sys.stderr.isatty() or a.every is not None
    if not show and not a.html:
        return None
    w = live.TraceWatch([trace_path], "otel", minutes=a.minutes, overrides=overrides)

    def tick():
        previous = pricing.active_prices()
        pricing.set_prices(prices)
        try:
            fr = w.tick()
        finally:
            pricing.set_prices(previous)
        if show:
            lines = live.frame_text(fr).split("\n")
            lines[0] = f"── {lines[0]} ──"
            print("\n".join(lines), file=sys.stderr, flush=True)
        if a.html:
            live.write_html(fr, every, a.html)
    return tick


def cmd_watch(a, ap):
    """Redraw a live view of the last --minutes every --every seconds (#87, #96)."""
    from . import live
    if a.minutes < 1 or a.every < 1:
        ap.error("--minutes and --every must be at least 1")
    overrides = load_overrides(a)
    if sum(map(bool, (a.otel, a.openai_agents, a.claude_code))) > 1:
        ap.error("use only one of --otel, --openai-agents and --claude-code")
    if a.otel or a.openai_agents:
        if a.scope is not None:
            ap.error("--scope applies to an Isomux office only; leave it out with --otel or --openai-agents")
        return _watch_loop(a, live.TraceWatch(a.otel or a.openai_agents, "otel" if a.otel else "openai_agents",
                                              minutes=a.minutes, overrides=overrides), "trace file")
    source = "claude_code" if a.claude_code else default_source()
    if source is None:
        print("tokensplit watch: " + NO_SOURCE, file=sys.stderr)
        raise SystemExit(2)
    if source == "codex":
        print("tokensplit watch: the live view does not read Codex sessions yet; "
              "`tokensplit report --codex` does (experimental)", file=sys.stderr)
        raise SystemExit(2)
    if source == "opencode":
        print("tokensplit watch: the live view does not read OpenCode sessions yet; "
              "`tokensplit report --opencode` does (experimental)", file=sys.stderr)
        raise SystemExit(2)
    if a.scope is not None and source != "isomux":
        ap.error("--scope applies to an Isomux office only")
    claude_dir = a.claude_code if isinstance(a.claude_code, str) else None
    if source == "claude_code":
        d = claude_dir or claude_code.default_dir()
        if not os.path.isdir(os.path.join(d, "projects")):
            ap.error(f"{d}: no Claude Code projects folder ({os.path.join(d, 'projects')})")
    _watch_loop(a, live.Watch(source, minutes=a.minutes, claude_dir=claude_dir, scope=a.scope or "mine",
                              overrides=overrides), "session")


def _watch_loop(a, w, what):
    import time
    from . import live
    # --now (hidden, for tests and QA): a fixed end of the window, to compare with report --until
    now_ms = int(parse_time(a.now).timestamp() * 1000) if a.now else None
    previous = pricing.active_prices()
    pricing.set_prices(pricing.load_prices(a.prices))
    tty = sys.stdout.isatty() and not a.once
    try:
        n = w.discover(now_ms)
        if n:  # the first frame reads each session's whole history, which can take a while
            print(f"tokensplit watch: reading {plural(n, what)} from the last {a.minutes} min...",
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
    if a.live:
        import tempfile
        from . import demo_live
        if a.minutes <= 0:
            ap.error("--minutes must be more than 0")
        root = a.dir or tempfile.mkdtemp(prefix="tokensplit-live-")
        if a.dir and os.path.isdir(os.path.join(a.dir, "projects")) and os.listdir(os.path.join(a.dir, "projects")):
            ap.error(f"{a.dir} already has a projects folder; use an empty or new folder")
        demo_live.run(os.path.abspath(root), a.minutes)
        return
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
                 codex_dir=(codex.default_dir() if a.codex is True else a.codex),
                 opencode_path=(opencode.default_dir() if a.opencode is True else a.opencode),
                 isomux_home=(os.path.expanduser("~") if a.isomux is True else a.isomux))
    sys.stdout.write(result.text())
    if result.failed:
        raise SystemExit(1)


def add_source_flags(p):
    """The flags that pick and read a source: report and check share them."""
    p.add_argument("--config", help="overrides file (.toml on Python 3.11+, or .json); default: "
                   "tokensplit.toml or tokensplit.json in the current directory, if present")
    p.add_argument("--no-config", action="store_true", help="do not look for an overrides file")
    p.add_argument("--otel", action="append", metavar="PATH",
                   help="read OpenTelemetry GenAI traces (OTLP/JSON file or folder); repeatable. Without --days/--since/--until every span counts")
    p.add_argument("--openai-agents", action="append", metavar="PATH",
                   help="read OpenAI Agents SDK trace exports (JSON lines of Trace/Span.export(), see "
                        "examples/openai_agents_jsonl.py); same rules and window defaults as --otel")
    p.add_argument("--claude-code", nargs="?", const=True, metavar="DIR",
                   help="read Claude Code sessions and sub-agents under DIR (default ~/.claude); "
                        "--scope does not apply")
    p.add_argument("--codex", nargs="?", const=True, metavar="DIR",
                   help="read Codex CLI rollouts and sub-agents under DIR (default $CODEX_HOME or ~/.codex); "
                        "experimental; --scope does not apply")
    p.add_argument("--opencode", nargs="?", const=True, metavar="PATH",
                   help="read OpenCode sessions and sub-agents from PATH, a database or a folder of opencode*.db "
                        "(default $XDG_DATA_HOME/opencode or ~/.local/share/opencode); experimental; "
                        "--scope does not apply")
    p.add_argument("--scope", choices=SCOPES,
                   help="Isomux office only. mine (default): only agents the office API shows for your token; "
                        "other sessions are skipped unread. all: every transcript on this machine (office owners)")
    p.add_argument("--jobs", type=int, metavar="N",
                   help="worker processes for reading files (default: the number of CPUs, at most 8; 1: none)")
    p.add_argument("--prices", help="JSON price file laid over the built-in prices (`tokensplit prices MODEL` "
                   "writes one to fill in); models it lists replace the built-in ones")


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
    add_source_flags(r)
    r.set_defaults(func=cmd_report)
    ck = sub.add_parser("check", help="test spend and coordination against the [budget] in tokensplit.toml; "
                        "exit 0 all OK, 2 any OVER, 1 error",
                        description="Reads the same sources as report (same flags). Limits: [budget] in "
                                    "tokensplit.toml or tokensplit.json (see docs/budgets.md).")
    ck.add_argument("--hours", type=float, default=24.0, help="window in hours, ending now (default 24); "
                    "day_usd limits are scaled to it")
    ck.add_argument("--json", action="store_true", help="print the results as JSON, for schedules and apps")
    ck.add_argument("--init", action="store_true", help="print a commented [budget] section filled from the "
                    "last 7 days, to add to tokensplit.toml")
    add_source_flags(ck)

    def check_error(message, _p=ck):  # usage errors exit 1: exit 2 means a limit is OVER
        _p.print_usage(sys.stderr)
        _p.exit(1, f"{_p.prog}: error: {message}\n")
    ck.error = check_error
    ck.set_defaults(func=cmd_check, parser=ck)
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
    rc.add_argument("--watch", action="store_true",
                    help="while the command runs, print the live view of its traces to stderr every --every seconds")
    rc.add_argument("--every", type=int, metavar="SECONDS",
                    help="with --watch: interval (default 30). Frames go to stderr only when it is a terminal, "
                         "or when --every is given")
    rc.add_argument("--minutes", type=int, default=60, help="with --watch: window, the last N minutes (default 60)")
    rc.add_argument("--html", metavar="PATH", help="with --watch: also write a page that reloads itself")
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
    wt.add_argument("--otel", action="append", metavar="PATH",
                    help="follow OpenTelemetry OTLP/JSON trace files (a file or a folder; repeatable), as for report")
    wt.add_argument("--openai-agents", action="append", metavar="PATH",
                    help="follow an OpenAI Agents SDK trace export (a file or a folder; repeatable), as for report")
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
    dm.add_argument("--live", action="store_true", help="instead, run a made-up team that keeps working, for "
                    "trying `tokensplit watch` and `tokensplit check` (prints the commands)")
    dm.add_argument("--minutes", type=float, default=60, help="with --live: stop after this long (default 60)")
    dm.add_argument("--dir", help="with --live: write into this folder (default: a new temporary folder)")
    dm.set_defaults(func=cmd_demo)
    dr = sub.add_parser("doctor", help="check an input before reporting on it, and say how to fix what is missing")
    dr.add_argument("path", nargs="?", help="a file or folder to recognize (default: the Isomux office on this machine if there is one, else ~/.claude)")
    dr.add_argument("--otel", action="append", metavar="PATH", help="check OpenTelemetry OTLP/JSON traces")
    dr.add_argument("--openai-agents", action="append", metavar="PATH", help="check an OpenAI Agents SDK export")
    dr.add_argument("--claude-code", nargs="?", const=True, metavar="DIR", help="check a Claude Code folder (~/.claude)")
    dr.add_argument("--codex", nargs="?", const=True, metavar="DIR",
                    help="check a Codex folder ($CODEX_HOME or ~/.codex; experimental)")
    dr.add_argument("--opencode", nargs="?", const=True, metavar="PATH",
                    help="check an OpenCode database or folder (~/.local/share/opencode; experimental)")
    dr.add_argument("--isomux", nargs="?", const=True, metavar="HOME", help="check an Isomux office (home folder, default ~)")
    dr.set_defaults(func=cmd_doctor)
    a = ap.parse_args(argv)
    p = getattr(a, "parser", None) or ap
    try:
        code = a.func(a, p)
    except (argparse.ArgumentTypeError, overrides_mod.ConfigError, ScopeError, pricing.PricesError,
            otel.OtelError, skillfile.SkillError) as e:
        if a.cmd == "check":  # a config or data error, not a usage error: no usage text
            print(f"tokensplit check: error: {e}", file=sys.stderr)
            raise SystemExit(1)
        p.error(str(e))
    if a.cmd == "check":
        raise SystemExit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
