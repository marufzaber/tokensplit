# SPDX-License-Identifier: Apache-2.0
"""`tokensplit doctor`: check an input before reporting on it, and say how to fix what is missing.

Read-only and deterministic. It recognizes the inputs tokensplit reads (an Isomux home, a Claude
Code folder, a Codex folder, an OpenCode database, OpenTelemetry OTLP/JSON traces, an OpenAI Agents SDK export), runs the checks
that decide whether a report will be useful, and prints one line per check:

    ✓ fine   ! the report works but something will be missing   ✗ the report cannot work

Each ! or ✗ line says in one sentence what is missing and how to fix it. Exit code 1 when any check
fails, else 0. Transcript sources are sampled (the most recent sessions), so it is quick on big
offices; trace sources are read in full with the same loader and labeling rules as `report`.
"""
import collections, glob, json, os, urllib.request

from . import codex, opencode, openai_agents, otel, pricing
from .sources import claude_projects, isomux_logs, session_id, transcript_files, unmapped_info
from .words import plural

SAMPLE = 50          # most recent transcripts read for transcript sources
OK, WARN, FAIL = "ok", "warn", "fail"
MARK = {OK: "✓", WARN: "!", FAIL: "✗"}
# Full URL: pipx installs do not ship docs/.
GUIDE = "https://github.com/marufzaber/tokensplit/blob/main/docs/sources.md"


class Result:
    def __init__(self, source, where, command):
        self.source, self.where, self.command, self.checks = source, where, command, []

    def add(self, level, text):
        self.checks.append((level, text))
        return self

    @property
    def failed(self):
        return any(lv == FAIL for lv, _ in self.checks)

    def text(self):
        lines = [f"tokensplit doctor: {self.source} in {self.where}"]
        lines += [f"{MARK[lv]} {t}" for lv, t in self.checks]
        warns = sum(lv == WARN for lv, _ in self.checks)
        if self.failed:
            lines.append(f"Verdict: not usable yet; fix the ✗ lines. Recipes per source: {GUIDE}")
        elif warns:
            lines.append(f"Verdict: usable, with {warns} gap{'s' if warns > 1 else ''} (! lines). Run: {self.command}")
        else:
            lines.append(f"Verdict: ready. Run: {self.command}")
        return "\n".join(lines) + "\n"


def source_lines(cmd):
    """One line per source tokensplit reads, with the `tokensplit <cmd>` for it (#67, #79)."""
    rec = ", or tokensplit record -- <your command>" if cmd == "report" else ""
    return [f"  Claude Code sessions:      tokensplit {cmd} --claude-code [DIR]   (default ~/.claude)",
            f"  Codex CLI sessions:        tokensplit {cmd} --codex [DIR]         (default ~/.codex; experimental)",
            f"  OpenCode sessions:         tokensplit {cmd} --opencode [PATH]     (default ~/.local/share/opencode; "
            "experimental)",
            f"  OpenAI Agents SDK exports: tokensplit {cmd} --openai-agents FILE",
            f"  OpenTelemetry traces:      tokensplit {cmd} --otel FILE{rec}"]


def no_data(home):
    """doctor with no argument on a machine with neither an Isomux office nor Claude Code sessions (#79)."""
    from .claude_code import default_dir
    r = Result("agent logs", home, "tokensplit report")
    return r.add(FAIL, f"No agent logs found here (no Claude Code sessions in {default_dir()}). "
                       "tokensplit reads:\n" + "\n".join(source_lines("doctor")) +
                       "\n  To capture OpenTelemetry traces with no setup: tokensplit record -- <your command>")


# ---- what is this? -------------------------------------------------------------------------

def _first_json(path):
    """The first JSON value in a .json or .jsonl file (whole file, else first non-empty line)."""
    try:
        with open(path) as fh:
            text = fh.read(2_000_000)
    except OSError:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    for line in text.splitlines():
        if line.strip():
            try:
                return json.loads(line)
            except ValueError:
                return None
    return None


def sniff(doc):
    """"otel", "openai_agents", "transcript" or None for one parsed JSON value."""
    if isinstance(doc, list) and doc:
        doc = doc[0]
    if not isinstance(doc, dict):
        return None
    if "resourceSpans" in doc:
        return "otel"
    if doc.get("object") in ("trace", "trace.span"):
        return "openai_agents"
    if doc.get("type") in ("user", "assistant", "summary", "system") and ("message" in doc or "sessionId" in doc):
        return "transcript"
    if doc.get("type") == "session_meta" and isinstance(doc.get("payload"), dict):
        return "codex_rollout"
    return None


def detect(path):
    """(kind, path) for a file or folder: isomux, claude_code, otel, openai_agents, transcript, or None."""
    path = os.path.expanduser(path)
    if os.path.isdir(path):
        if os.path.isdir(os.path.join(path, ".isomux", "provider-homes")):
            return "isomux", path
        if os.path.basename(os.path.normpath(path)) == ".isomux" or os.path.isdir(os.path.join(path, "provider-homes")):
            return "isomux", os.path.dirname(os.path.normpath(path))
        if os.path.isdir(os.path.join(path, "projects")):
            return "claude_code", path
        if codex.rollout_files([path]):
            return "codex", path
        if opencode.find_dbs(path):
            return "opencode", path
        files = sorted(glob.glob(os.path.join(path, "**", "*.json*"), recursive=True))
        for f in files[:20]:
            kind = sniff(_first_json(f))
            if kind:
                return kind, path
        return None, path
    if os.path.isfile(path):
        if _sqlite(path):
            return "opencode", path
        return sniff(_first_json(path)), path
    return "missing", path


def _sqlite(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


# ---- checks per source ---------------------------------------------------------------------

def _prices_fix(models, flag="--prices"):
    names = " ".join(sorted(models)[:5])
    return (f"`tokensplit prices {names} > my-prices.json` writes a price file for them; fill in their "
            f"rates (USD per million tokens), then add {flag} my-prices.json.")


def _priced_check(r, calls, unpriced, models, flag="--prices"):
    if not calls:
        return
    if unpriced == calls:
        r.add(WARN, f"No prices for any model ({', '.join(sorted(models)[:3])}): the report shows shares of tokens "
                    f"instead of dollars. Fix: {_prices_fix(models, flag)}")
    elif unpriced:
        r.add(WARN, f"{unpriced:,} of {calls:,} calls use models with no price ({', '.join(sorted(models)[:3])}); "
                    f"they count as $0. Fix: {_prices_fix(models, flag)}")
    else:
        r.add(OK, "Every model has a price.")


def check_traces(paths, kind):
    """OTel OTLP/JSON or an OpenAI Agents SDK export, read with the same loader as `report`."""
    flag = "--otel" if kind == "otel" else "--openai-agents"
    name = "OpenTelemetry traces" if kind == "otel" else "OpenAI Agents SDK traces"
    r = Result(name, ", ".join(paths), "tokensplit report " + " ".join(f"{flag} {p}" for p in paths))
    q = collections.Counter()
    try:
        spans = (otel.load_spans if kind == "otel" else openai_agents.load_spans)(paths, q)
    except otel.OtelError as e:
        return r.add(FAIL, f"{e}.")
    bad = q.get("otel_lines_unreadable", 0) + q.get("otel_spans_unreadable", 0)
    if not spans:
        hint = ("one OTLP export request per file or per line ({\"resourceSpans\": [...]})" if kind == "otel" else
                "JSON lines of Trace.export() / Span.export(), e.g. from examples/openai_agents_jsonl.py")
        return r.add(FAIL, f"No spans found{f' ({bad:,} unreadable lines)' if bad else ''}. "
                           f"Fix: the files must hold {hint}.")
    r.add(OK if not bad else WARN, f"{len(spans):,} spans in {len({s['trace'] for s in spans}):,} traces"
                                   + (f"; {bad:,} unreadable lines or items are skipped." if bad else "."))
    ops = collections.Counter(s["attrs"].get("gen_ai.operation.name") for s in spans)
    if kind == "otel" and not (set(ops) - {None}):
        if any("openinference.span.kind" in sp["attrs"] or any(k.startswith("llm.token_count") for k in sp["attrs"])
               for sp in spans):
            return r.add(FAIL, "These spans use OpenInference attributes (openinference.span.kind, llm.token_count.*), "
                               "not the OpenTelemetry GenAI conventions (gen_ai.*) that tokensplit reads. Fix: use an "
                               f"instrumentation that emits gen_ai.* attributes ({GUIDE}).")
        return r.add(FAIL, "No GenAI spans: no span has gen_ai.operation.name, so the instrumentation does not follow "
                           "the OpenTelemetry GenAI semantic conventions. Fix: use a GenAI instrumentation for your "
                           f"framework ({GUIDE}).")
    inference = [s for s in spans if s["attrs"].get("gen_ai.operation.name") in otel.INFERENCE]
    with_usage = [s for s in inference if otel._usage(s)]
    agent_usage = [s for s in spans if s["attrs"].get("gen_ai.operation.name") == "invoke_agent" and otel._usage(s)]
    old = sum(1 for s in inference if "gen_ai.usage.prompt_tokens" in s["attrs"] or "gen_ai.usage.completion_tokens" in s["attrs"])
    if not inference:
        r.add(FAIL, "No model-call spans (chat, generate_content, text_completion). Fix: instrument the model "
                    "client as well as the agents.")
    elif not with_usage and not agent_usage:
        r.add(FAIL, f"No token counts: none of the {len(inference):,} model calls has gen_ai.usage.input_tokens / "
                    "output_tokens. Fix: turn on usage capture in the instrumentation"
                    + (" (the SDK exports usage on generation and response spans)." if kind != "otel" else "."))
    else:
        missing = len(inference) - len(with_usage)
        r.add(OK if not missing else WARN,
              f"{plural(len(with_usage), 'model call')} with token counts"
              + (f"; {missing:,} without (they are not counted)." if missing else ".")
              + (f" {old:,} use the older gen_ai.usage.prompt_tokens / completion_tokens names, read as input / output."
                 if old else ""))
    agents = {otel._agent_name(s) for s in spans if s["attrs"].get("gen_ai.operation.name") == "invoke_agent"}
    calls = list(otel.calls_from_spans(spans))
    unmapped = sum(1 for c in calls if c["agent"] == otel.NO_AGENT)
    if not agents:
        r.add(WARN, "No agent names: no invoke_agent spans, so every call is \"Unmapped\". Fix: instrument the agents "
                    "(gen_ai.agent.name on an invoke_agent span around each agent run).")
    else:
        r.add(OK if not unmapped else WARN, f"{plural(len(agents), 'agent')} ({', '.join(sorted(agents)[:4])}"
              f"{', …' if len(agents) > 4 else ''})"
              + (f"; {plural(unmapped, 'call')} outside any agent span, shown as Unmapped." if unmapped else "."))
    handoffs = sum(1 for s in spans if s["attrs"].get("gen_ai.transfer.mode") or s["attrs"].get("gen_ai.transfer.target.name"))
    plans = ops.get("plan", 0)
    agent_tools = sum(1 for c in calls if c["sender"])
    if not (handoffs or plans or agent_tools):
        r.add(WARN, "No hand-off markers (gen_ai.transfer.*, agents called as tools, handoff or plan spans): "
                    "coordination will read 0% and who-causes-whom will be empty. Fix: only frameworks that record "
                    "hand-offs can show coordination; see " + GUIDE + ".")
    else:
        r.add(OK, f"Hand-offs are marked: {plural(handoffs, 'transfer')}, {plural(agent_tools, 'call')} started by another "
                  "agent" + (f", {plural(plans, 'plan span')}." if plans else "."))
    unpriced = [c for c in calls if not c["priced"] and sum(c["tokens"].values()) > 0]
    _priced_check(r, len(calls), len(unpriced), {str(c["model"]) for c in unpriced})
    if kind == "openai_agents" and any(s["name"] == "chat" and "gen_ai.request.model" not in s["attrs"] for s in inference):
        r.add(WARN, "Response spans carry no model name in the SDK's export, so those calls cannot be priced; "
                    "the report still counts their tokens.")
    return r


def _sample(files):
    files = sorted(files, key=lambda f: os.path.getmtime(f[0]), reverse=True)
    return files[:SAMPLE]


def _transcript_stats(files):
    """(sessions with model calls, calls, unpriced calls, unpriced models) over a sample."""
    sessions = calls = unpriced = 0
    models = set()
    for f, _ in files:
        n = 0
        try:
            with open(f) as fh:
                for line in fh:
                    if '"usage"' not in line:
                        continue
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    m = e.get("message") or {}
                    if e.get("type") == "assistant" and m.get("usage"):
                        n += 1
                        model = m.get("model")
                        if model != "<synthetic>" and pricing.cost(model, m["usage"]) is None:
                            unpriced += 1
                            models.add(str(model))
        except OSError:
            continue
        calls += n
        sessions += n > 0
    return sessions, calls, unpriced, models


def _default_claude_dir():
    from .claude_code import default_dir
    return default_dir()


def check_claude_code(claude_dir):
    r = Result("Claude Code sessions", claude_dir, "tokensplit report --claude-code" +
               ("" if os.path.normpath(claude_dir) == os.path.normpath(_default_claude_dir()) else f" {claude_dir}"))
    proj = os.path.join(claude_dir, "projects")
    if not os.path.isdir(proj):
        return r.add(FAIL, f"No projects folder at {proj}. Fix: point at the folder Claude Code writes to "
                           "(~/.claude, or $CLAUDE_CONFIG_DIR if you set it).")
    files = transcript_files([proj])
    if not files:
        return r.add(FAIL, "No session transcripts (projects/*/*.jsonl). Fix: run Claude Code at least once, and "
                           "keep transcripts (cleanupPeriodDays in settings.json deletes old ones).")
    subs = sum(1 for _, is_sub in files if is_sub)
    r.add(OK, f"{plural(len(files) - subs, 'session')} and {plural(subs, 'sub-agent transcript')} in "
              f"{plural(len({os.path.dirname(f) for f, s in files if not s}), 'project')}.")
    sessions, calls, unpriced, models = _transcript_stats(_sample(files))
    if not calls:
        return r.add(FAIL, f"No model calls with token usage in the {min(len(files), SAMPLE)} most recent transcripts. "
                           "Fix: these files may be from an old Claude Code version; run a new session.")
    r.add(OK, f"Token usage present: {plural(calls, 'model call')} in the {min(len(files), SAMPLE)} most recent transcripts.")
    metas = glob.glob(os.path.join(proj, "*", "*", "subagents", "*.meta.json"))
    if subs and not metas:
        r.add(WARN, "Sub-agents have no .meta.json, so they show as \"sub-agent\" without their type. "
                    "Fix: a newer Claude Code writes it.")
    _priced_check(r, calls, unpriced, models)
    return r


def check_codex(codex_dir):
    """A Codex home (experimental, #114): rollouts found, readable, with per-call usage, priced."""
    r = Result("Codex CLI sessions (experimental)", codex_dir, "tokensplit report --codex" +
               ("" if os.path.normpath(codex_dir) == os.path.normpath(codex.default_dir()) else f" {codex_dir}"))
    files = codex.rollout_files([codex_dir])
    if not files:
        return r.add(FAIL, f"No rollouts under {os.path.join(codex_dir, 'sessions')}. Fix: point at the folder Codex "
                           "writes to ($CODEX_HOME, default ~/.codex), and run Codex at least once.")
    zst = [f for f in files if f.endswith(".zst")]
    unread = [f for f in zst if not codex.readable(f)]
    subs = sum(1 for f in files if f not in unread and codex.is_sub(codex.header(f)))
    r.add(OK, f"{plural(len(files) - subs, 'thread')} and {plural(subs, 'sub-agent thread')}.")
    zst_fix = "Fix: Python 3.14+ reads them, or `pip install zstandard`."
    if len(unread) == len(files):  # the compression is the cause, not the Codex version
        return r.add(FAIL, f"Every rollout is compressed (.jsonl.zst) and this Python cannot read them, so no usage "
                           f"can be checked. {zst_fix}")
    if unread:
        r.add(WARN, f"{plural(len(unread), 'compressed rollout')} (.jsonl.zst) cannot be read on this Python. {zst_fix}")
    recent = sorted((f for f in files if f not in unread), key=os.path.getmtime, reverse=True)[:SAMPLE]
    calls, records, unverified, models = 0, 0, 0, collections.Counter()
    for f in recent:
        ents, stats = codex.entries(f)
        unverified += stats.get("codex_sessions_unverified", 0)
        with codex.open_text(f) as fh:
            records += sum(1 for line in fh if '"token_usage_record"' in line)
        for e in ents:
            if e["type"] == "assistant":
                calls += 1
                m = e["message"]
                if pricing.cost(m.get("model"), m["usage"]) is None and sum(m["usage"].values()):
                    models[str(m.get("model"))] += 1
    if not calls:
        return r.add(FAIL, f"No model calls with token usage in the {len(recent)} most recent rollouts. Fix: these may "
                           "be from a Codex version that recorded no usage; run a new session.")
    r.add(OK if records else WARN, f"Token usage present: {plural(calls, 'model call')} in the {len(recent)} most "
          "recent rollouts" + ("." if records else ", from token_count events (an older Codex): calls are counted "
                               "per response, and the model comes from each turn's settings."))
    if unverified:
        r.add(WARN, f"{plural(unverified, 'older forked or sub-agent thread')} cannot tell its inherited usage from its "
                    "own, so its calls are not counted. Fix: a newer Codex writes per-call usage records.")
    _priced_check(r, calls, sum(models.values()), set(models))
    r.add(WARN, "Codex support is experimental: built from Codex's source, not yet checked against real logs.")
    return r


def check_opencode(path):
    """OpenCode databases (experimental, #118): found, readable without touching OpenCode's folder,
    sessions with per-call usage, priced."""
    import contextlib, sqlite3
    r = Result("OpenCode sessions (experimental)", path, "tokensplit report --opencode" +
               ("" if os.path.normpath(path) == os.path.normpath(opencode.default_dir()) else f" {path}"))
    dbs = opencode.find_dbs(path)
    if not dbs:
        return r.add(FAIL, f"No OpenCode database (opencode*.db) at {path}. Fix: point at the folder OpenCode keeps its "
                           "data in ($XDG_DATA_HOME/opencode, default ~/.local/share/opencode), or at the .db file.")
    try:
        with contextlib.closing(sqlite3.connect(":memory:")) as con:
            con.execute("SELECT json_extract('{\"a\": 1}', '$.a'), dense_rank() OVER (ORDER BY 1)").fetchone()
    except sqlite3.Error:
        return r.add(FAIL, f"This Python's SQLite ({sqlite3.sqlite_version}) lacks JSON or window functions. Fix: use "
                           "a Python built with SQLite 3.25 or newer.")
    import collections
    quality = collections.Counter()
    with opencode.Snapshot() as snap:
        found = opencode.collect(dbs, snap, 0, quality)
        direct = sum(1 for db in dbs if snap.opened.get(db) and snap.opened[db][1] != opencode.COPY)
        if quality["opencode_dbs_unsettled"]:
            r.add(WARN if found else FAIL, f"{plural(quality['opencode_dbs_unsettled'], 'database')} kept changing "
                                           "while it was copied (OpenCode busy), so it was not read. Fix: run again "
                                           "in a moment.")
        if quality["opencode_dbs_unread"]:
            r.add(WARN if found else FAIL, f"{plural(quality['opencode_dbs_unread'], 'database')} could not be read, "
                                           "even from a copy. Fix: check the file's permissions.")
        if not found:
            if not r.checks:  # read, but empty
                r.add(FAIL, "No sessions in the database. Fix: run OpenCode at least once.")
            return r
        subs = sum(1 for _, s, _ in found if s["parent"])
        v1 = sum(1 for _, s, _ in found if s["version"] == 1)
        r.add(OK, f"{plural(len(found) - subs, 'session')} and {plural(subs, 'sub-agent session')}"
              + (f" ({v1} from OpenCode 1.x)." if v1 else ".")
              + (" Read in place, read-only." if direct == len(dbs) else
                 f" {plural(snap.copies, 'database')} read from a temporary copy (recent rows not yet in the main "
                 "file, or busy)."))
        recent = sorted(found, key=lambda f: f[1]["updated"], reverse=True)[:SAMPLE]
        calls, models = 0, collections.Counter()
        for db, s, _ in recent:
            ents, _stats = opencode.entries(opencode.job_path(db, s))
            for e in ents:
                if e["type"] == "assistant":
                    calls += 1
                    m = e["message"]
                    if pricing.cost(m.get("model"), m["usage"]) is None and sum(m["usage"].values()):
                        models[str(m.get("model"))] += 1
    if not calls:
        return r.add(FAIL, f"No model calls with token usage in the {len(recent)} most recent sessions. Fix: run a new "
                           "session; calls that failed before the model answered record no usage.")
    r.add(OK, f"Token usage present: {plural(calls, 'model call')} in the {len(recent)} most recent sessions.")
    _priced_check(r, calls, sum(models.values()), set(models))
    r.add(WARN, "OpenCode support is experimental: built from OpenCode's source and checked against a few real sessions "
                "without tools; tools and sub-agents are not yet checked against real logs.")
    return r


def _office_api(token, timeout=5):
    req = urllib.request.Request("http://localhost:4000/agents?back=1", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return len(json.load(resp))


def check_isomux(home):
    r = Result("Isomux office", os.path.join(home, ".isomux"), "tokensplit report --days 14")
    projects = claude_projects(home)
    if not projects:
        return r.add(FAIL, f"No Claude Code transcripts under {os.path.join(home, '.isomux', 'provider-homes')}. "
                           "Fix: run tokensplit on the machine (and as the user) that runs the office.")
    files = transcript_files(projects)
    logs = isomux_logs(home)
    agent_dirs = glob.glob(os.path.join(logs, "agent-*"))
    r.add(OK if files else FAIL, f"{len(files):,} transcripts in {len(projects)} provider home(s)." if files else
          "No transcripts yet. Fix: let the office's agents run at least one turn.")
    if not files:
        return r
    if not agent_dirs:
        r.add(WARN, f"No agent logs in {logs}: sessions cannot be matched to agents and show as Unmapped. "
                    "Fix: keep ~/.isomux/logs for the whole window.")
    else:
        logged = {os.path.basename(f)[:-6] for d in agent_dirs for f in glob.glob(os.path.join(d, "*.jsonl"))}
        # Isomux's own chat summaries never have an agent log; they are counted as monitoring
        sample = [(f, sub) for f, sub in _sample(files) if session_id(f, sub) in logged or sub or not unmapped_info(f)[1]]
        matched = sum(1 for f, is_sub in sample if session_id(f, is_sub) in logged)
        good = matched >= 0.8 * len(sample)
        r.add(OK if good else WARN,
              f"{matched} of the {len(sample)} most recent agent sessions match an agent log ({len(agent_dirs):,} agents)."
              + ("" if good else " The others show as Unmapped: scripts, schedules, or agents whose logs were deleted. "
                                 "Fix: keep ~/.isomux/logs for the whole window."))
    token = os.environ.get("ISOMUX_AGENT_TOKEN")
    if not token:
        r.add(WARN, "ISOMUX_AGENT_TOKEN is not set: agent names and rooms cannot load, and --scope mine (the default) "
                    "stops. Fix: run as an office agent, or use --scope all on the office machine.")
    else:
        try:
            n = _office_api(token)
            r.add(OK, f"Office API reachable: {n:,} live agents visible to this token.")
        except Exception as e:  # noqa: BLE001 - any failure means the same fix
            r.add(WARN, f"Office API not reachable at localhost:4000 ({type(e).__name__}): names and rooms will be "
                        "missing and --scope mine stops. Fix: run where the office runs.")
    sessions, calls, unpriced, models = _transcript_stats(_sample(files))
    if not calls:
        r.add(FAIL, "No model calls with token usage in the most recent transcripts.")
    else:
        _priced_check(r, calls, unpriced, models)
    return r


def run(path=None, otel_paths=None, openai_paths=None, claude_dir=None, isomux_home=None, codex_dir=None,
        opencode_path=None):
    """The Result for the given input; with nothing given, the Isomux office if there is one, else ~/.claude."""
    if otel_paths:
        return check_traces(otel_paths, "otel")
    if openai_paths:
        return check_traces(openai_paths, "openai_agents")
    if claude_dir:
        return check_claude_code(os.path.expanduser(claude_dir))
    if codex_dir:
        return check_codex(os.path.expanduser(codex_dir))
    if opencode_path:
        return check_opencode(os.path.expanduser(opencode_path))
    if isomux_home:
        return check_isomux(os.path.expanduser(isomux_home))
    if path is None:
        home = os.path.expanduser("~")
        if claude_projects(home) or os.path.isdir(isomux_logs(home)):  # as `report` decides (#73)
            return check_isomux(home)
        from .claude_code import default_dir
        if os.path.isdir(os.path.join(default_dir(), "projects")):
            return check_claude_code(default_dir())
        if codex.rollout_files([codex.default_dir()]):
            return check_codex(codex.default_dir())
        if opencode.find_dbs(opencode.default_dir()):
            return check_opencode(opencode.default_dir())
        return no_data(home)
    kind, where = detect(path)
    if kind == "isomux":
        return check_isomux(where)
    if kind == "claude_code":
        return check_claude_code(where)
    if kind in ("otel", "openai_agents"):
        return check_traces([where], kind)
    if kind == "codex":
        return check_codex(where)
    if kind == "opencode":
        return check_opencode(where)
    r = Result("input", path, "tokensplit report")
    if kind == "missing":
        return r.add(FAIL, f"{path}: no such file or folder.")
    if kind == "codex_rollout":
        return r.add(FAIL, "This is a single Codex rollout. Fix: point at the Codex folder instead "
                           "(tokensplit doctor --codex ~/.codex).")
    if kind == "transcript":
        return r.add(FAIL, "This is a single Claude Code transcript. Fix: point at the Claude Code folder instead "
                           "(tokensplit doctor --claude-code ~/.claude).")
    return r.add(FAIL, "Not a format tokensplit reads: expected an Isomux home, a Claude Code folder (with projects/), "
                       "OTLP/JSON traces ({\"resourceSpans\": ...}) or an OpenAI Agents SDK export "
                       f"({{\"object\": \"trace.span\", ...}}). Recipes: {GUIDE}.")
