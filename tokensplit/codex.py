# SPDX-License-Identifier: Apache-2.0
"""Source: Codex CLI rollouts (experimental, #114). Read-only.

Codex writes one JSON-lines rollout per thread (openai/codex, codex-rs/rollout):
  $CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl   (CODEX_HOME defaults to ~/.codex)
  $CODEX_HOME/archived_sessions/...                                   archived threads
Optionally compressed to .jsonl.zst once a week old (feature "local_thread_store_compression", off by
default): read with the standard library on Python 3.14+, else with the zstandard package if it is
installed, else skipped and counted in the data-quality box.

Each line is {"timestamp", "ordinal"?, "type", "payload"}. This module turns a rollout into entries
in Claude Code's transcript shape, so attribute.SessionParser labels Codex calls with the same rules
(who started the turn, the tools used, carry, waste, stall):
  - a model call is a `token_usage_record` (one per sampling request, since Codex 2026-08); its tools
    are the function / custom / local-shell calls written since the previous record (Codex writes a
    tool call when the model emits it, and the call's usage when the response completes). Older
    rollouts without records use `event_msg` `token_count` (last_token_usage, once per response).
  - usage: input_tokens includes cached_input_tokens (and cache writes), as OpenAI counts them.
  - shell tools (exec_command, shell, local_shell_call) are read as Bash, so the program allowlist,
    the office-API rules and the waste/stall rules apply; Codex's own multi-agent tools are
    coordination (tokensplit.classify).
  - who started a turn: `turn_started.turn_attribution` (an initiating agent, or the trigger), an
    `inter_agent_communication` that triggers a turn, else the user message's text (the Isomux
    headers, or a plain prompt).
Two traps, each tested:
  - a forked thread copies its parent's history, usage records included: a record counts only when
    its thread_id is the file's own thread;
  - a sub-agent's file starts with inherited parent context (before subagent_history_start_ordinal):
    those lines are skipped; an older sub-agent or fork whose inherited usage cannot be told apart
    counts as unverified, with no usage.
Prompts, command text, patches and tool output are read only to label calls; none of it reaches a
report.
"""
import glob, json, os, re, shlex
from datetime import datetime

MAIN = "main"
SUBAGENT = "sub-agent"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.:+-]{0,39}$")
_ROLLOUT = re.compile(r"^rollout-.+\.jsonl(\.zst)?$")
_CONTEXT = re.compile(r"^\s*(<[a-z_]+>|# AGENTS\.md instructions)")  # Codex's own user-role context
SHELL_TOOLS = {"exec_command", "shell", "shell_command", "container.exec", "local_shell"}
SOURCE = "codex"


def default_dir():
    """Where Codex writes: $CODEX_HOME when set, else ~/.codex."""
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def office_homes(home=None):
    """The Codex homes of an Isomux office: the office's (~/.isomux/codex-home) and each member's own
    provider home (~/.isomux/provider-homes/<member>/codex)."""
    home = home or os.path.expanduser("~")
    homes = [os.path.join(home, ".isomux", "codex-home")]
    homes += sorted(glob.glob(os.path.join(home, ".isomux", "provider-homes", "*", "codex")))
    return [h for h in homes if os.path.isdir(os.path.join(h, "sessions"))
            or os.path.isdir(os.path.join(h, "archived_sessions"))]


def is_rollout(path):
    return bool(_ROLLOUT.match(os.path.basename(path)))


def rollout_files(homes):
    """Every rollout file (plain or .zst) under the given Codex homes."""
    out = []
    for h in homes:
        for sub in ("sessions", "archived_sessions"):
            for pat in ("rollout-*.jsonl", "rollout-*.jsonl.zst"):
                out += glob.glob(os.path.join(h, sub, "**", pat), recursive=True)
    return sorted(set(out))


def _zstd_open(path):
    try:
        from compression import zstd  # Python 3.14+
        return zstd.open(path, "rt", encoding="utf-8", errors="replace")
    except ImportError:
        pass
    try:
        import zstandard  # optional, only when installed
        return zstandard.open(path, "rt", encoding="utf-8", errors="replace")
    except ImportError:
        return None


def open_text(path):
    """A text file object for a rollout, or None when it is compressed and no zstd reader is available."""
    if path.endswith(".zst"):
        return _zstd_open(path)
    return open(path, encoding="utf-8", errors="replace")


def readable(path):
    fh = open_text(path)
    if fh is None:
        return False
    fh.close()
    return True


_HEADERS = {}


def header(path):
    """The rollout's session_meta payload ({} when there is none or the file cannot be read)."""
    if path in _HEADERS:
        return _HEADERS[path]
    meta = {}
    try:
        fh = open_text(path)
        if fh is not None:
            with fh:
                for i, line in enumerate(fh):
                    if i > 5:
                        break
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("type") == "session_meta" and isinstance(e.get("payload"), dict):
                        meta = e["payload"]
                        break
    except OSError:
        pass
    _HEADERS[path] = meta
    return meta


def _subagent(meta):
    src = meta.get("source")
    return src.get("subagent") if isinstance(src, dict) else None


def is_sub(meta):
    return bool(meta.get("parent_thread_id")) or _subagent(meta) is not None


def root_id(meta):
    """The id of the session's root thread: Isomux names a Codex agent's session by it."""
    return str(meta.get("session_id") or meta.get("id") or "")


def _name(value, fallback):
    value = str(value or "").strip()
    return value if _NAME.match(value) else fallback


def agent_name(meta):
    """'main', or a sub-agent's name: the last part of its agent path (/root/tests -> tests), the same
    name its messages carry; else its role, nickname or kind (review, compact, ...)."""
    sub = _subagent(meta)
    if sub is None and not meta.get("parent_thread_id"):
        return MAIN
    if isinstance(sub, str):
        return _name(sub, SUBAGENT)
    spawn = (sub or {}).get("thread_spawn") if isinstance(sub, dict) else None
    spawn = spawn if isinstance(spawn, dict) else {}
    path = meta.get("agent_path") or spawn.get("agent_path")
    if path:
        return _sender_of(path)
    return _name(meta.get("agent_role") or spawn.get("agent_role") or meta.get("agent_nickname")
                 or spawn.get("agent_nickname"), SUBAGENT)


def project_name(meta):
    return _name(os.path.basename(str(meta.get("cwd") or "").rstrip("/")), "?")


def _ms(ts):
    try:
        return int(datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def _text(content):
    if isinstance(content, str):
        return content
    return "\n".join(str(c.get("text", "")) for c in content or [] if isinstance(c, dict))


def _usage(u):
    """Claude-shaped usage from a Codex TokenUsage (input_tokens includes cached reads and writes)."""
    u = u if isinstance(u, dict) else {}
    num = lambda k: max(0, int(u.get(k) or 0))
    inp, cached, write = num("input_tokens"), num("cached_input_tokens"), num("cache_write_input_tokens")
    return {"input_tokens": max(0, inp - cached - write), "cache_read_input_tokens": min(cached, inp),
            "cache_creation_input_tokens": write, "output_tokens": num("output_tokens")}


def _shell_command(cmd):
    if isinstance(cmd, list):
        cmd = [str(x) for x in cmd]
        if len(cmd) >= 3 and os.path.basename(cmd[0]) in ("bash", "sh", "zsh") and cmd[1] in ("-lc", "-c"):
            return cmd[2]
        return shlex.join(cmd)
    return str(cmd or "")


def _tool(name, args, call_id, namespace=None):
    """A tool_use block in Claude Code's shape for a Codex tool call."""
    if not isinstance(args, dict):
        try:
            args = json.loads(args) if isinstance(args, str) and args.strip().startswith("{") else {"input": args}
        except ValueError:
            args = {"input": args}
    if name in SHELL_TOOLS:
        return {"type": "tool_use", "id": call_id, "name": "Bash",
                "input": {"command": _shell_command(args.get("cmd", args.get("command")))}}
    if namespace:
        name = "mcp__" + str(namespace).strip("_").replace("mcp__", "", 1) + "__" + str(name)
    return {"type": "tool_use", "id": call_id, "name": str(name or "tool"), "input": args}


def _sender_of(path):
    """An agent path as a name: /root is the main thread ("main"), /root/reviewer is "reviewer"."""
    if not path:
        return None
    parts = [x for x in str(path).split("/") if x]
    return MAIN if parts in ([], ["root"]) else _name(parts[-1], "agent")


def _turn_trigger(attribution):
    """(trigger, sender) from turn_started.turn_attribution, or None to classify the prompt's text."""
    a = attribution if isinstance(attribution, dict) else {}
    if a.get("initiating_agent_path"):
        return "agent", _sender_of(a["initiating_agent_path"])
    trig = a.get("turn_trigger")
    if trig in (None, "", "user", "queue", "composer"):
        return None
    if trig == "goal":
        return "self_reminder", None
    return "system", None


def entries(path, meta=None):
    """(entries in Claude Code's transcript shape, stats) for one rollout. stats: counts for the
    data-quality box ("codex_*") and "web_search_ms" (the times of web searches)."""
    meta = header(path) if meta is None else meta
    stats = {"web_search_ms": []}
    fh = open_text(path)
    if fh is None:  # compressed, no zstd reader: counted where the files are listed
        return [], stats
    lines = []
    with fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and isinstance(e.get("payload"), (dict, list)):
                lines.append(e)
    own = str(meta.get("id") or "")
    start = meta.get("subagent_history_start_ordinal")
    has_records = any(e.get("type") == "token_usage_record" for e in lines)
    inherited_unknown = False
    if not has_records and (start is not None or meta.get("forked_from_id")):
        # an older sub-agent or fork: its copied token_count lines cannot all be told apart
        inherited_unknown = start is None or not any(isinstance(e.get("ordinal"), int) for e in lines)
    if inherited_unknown:
        stats["codex_sessions_unverified"] = 1

    out, model, n = [], None, 0
    tools, texts, web = [], [], 0       # since the previous model call
    emitted, waiting = set(), {}         # tool ids already in a call; outputs waiting for theirs
    pending = None                       # (trigger, sender, text) of a turn whose prompt is not out yet
    last_total = None

    def prompt(ts, text, trigger=None):
        e = {"type": "user", "timestamp": ts, "message": {"role": "user", "content": text}}
        if trigger:
            e["_trigger"] = trigger
        out.append(e)

    def flush_pending(ts):
        """A turn whose first call comes before any user message: an agent's message, or Codex itself."""
        nonlocal pending
        if pending is not None:
            prompt(ts, pending[2], pending[:2] if pending[0] else ("system", None))
            pending = None

    def call(ts, usage, rid, mdl):
        nonlocal n, tools, texts, web
        flush_pending(ts)
        n += 1
        content = tools + [{"type": "text", "text": t} for t in texts]
        out.append({"type": "assistant", "timestamp": ts,
                    "message": {"id": rid or f"codex-call-{n}", "model": mdl or model, "usage": usage,
                                "content": content}})
        ms = _ms(ts)
        stats["web_search_ms"] += [ms] * web if ms is not None else []
        for b in tools:
            emitted.add(b["id"])
            if b["id"] in waiting:
                out.append(waiting.pop(b["id"]))
        tools, texts, web = [], [], 0

    def drop_call():
        nonlocal tools, texts, web
        for b in tools:
            waiting.pop(b["id"], None)
        tools, texts, web = [], [], 0

    for e in lines:
        ts, kind, p = e.get("timestamp"), e.get("type"), e.get("payload")
        if not isinstance(p, dict):
            continue
        if start is not None and isinstance(e.get("ordinal"), int) and e["ordinal"] < start:
            if kind == "token_usage_record" or (kind == "event_msg" and p.get("type") == "token_count"):
                stats["codex_inherited_usage_skipped"] = stats.get("codex_inherited_usage_skipped", 0) + 1
            continue  # the parent's context, inherited when the sub-agent was spawned
        if kind == "turn_context":
            model = p.get("model") or model
        elif kind == "event_msg":
            t = p.get("type")
            if t == "turn_started":
                trig = _turn_trigger(p.get("turn_attribution"))
                text = pending[2] if pending else ""
                if trig:
                    pending = (trig[0], trig[1], text)
                elif pending is None:
                    pending = (None, None, "")  # an inter-agent message just before keeps its sender
            elif t == "token_count" and not has_records and not inherited_unknown:
                info = p.get("info") if isinstance(p.get("info"), dict) else None
                if info and info.get("last_token_usage"):
                    total = json.dumps(info.get("total_token_usage"), sort_keys=True)
                    if total != last_total:  # the same totals again: a repeat, not a new call
                        last_total = total
                        call(ts, _usage(info["last_token_usage"]), None, None)
        elif kind == "inter_agent_communication" and p.get("trigger_turn"):
            pending = ("agent", _sender_of(p.get("author")), str(p.get("content") or ""))
        elif kind == "token_usage_record":
            if str(p.get("thread_id") or "") != own:
                stats["codex_copied_usage_skipped"] = stats.get("codex_copied_usage_skipped", 0) + 1
                drop_call()  # its tools belong to the copied call, not to the next real one
                continue
            call(ts, _usage(p.get("usage")), p.get("response_id"), p.get("model"))
        elif kind == "response_item":
            t = p.get("type")
            if t == "message":
                role, text = p.get("role"), _text(p.get("content"))
                if role == "user":
                    if _CONTEXT.match(text):
                        continue  # Codex's own context (environment, AGENTS.md, notices): not who started a turn
                    trig = pending[:2] if pending and pending[0] else None
                    pending = None
                    prompt(ts, text, trig)
                elif role == "assistant" and text:
                    texts.append(text)
            elif t == "function_call":
                tools.append(_tool(p.get("name"), p.get("arguments"), p.get("call_id"), p.get("namespace")))
            elif t == "custom_tool_call":
                tools.append(_tool(p.get("name"), {"input": p.get("input", "")}, p.get("call_id"),
                                   p.get("namespace")))
            elif t == "local_shell_call":
                action = p.get("action") if isinstance(p.get("action"), dict) else {}
                tools.append(_tool("local_shell", {"command": action.get("command")},
                                   p.get("call_id") or p.get("id")))
            elif t == "web_search_call":
                web += 1
                tools.append({"type": "tool_use", "id": p.get("id") or f"ws-{len(out)}", "name": "WebSearch",
                              "input": {"action": p.get("action")}})
            elif t == "tool_search_call":
                tools.append({"type": "tool_use", "id": p.get("call_id") or f"ts-{len(out)}", "name": "ToolSearch",
                              "input": {"arguments": p.get("arguments")}})
            elif t in ("function_call_output", "custom_tool_call_output", "tool_search_output"):
                cid = p.get("call_id")
                output = p.get("output")
                result = {"type": "user", "timestamp": ts, "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": cid,
                     "content": output if isinstance(output, str) else json.dumps(output)}]}}
                if cid in emitted:
                    out.append(result)
                else:
                    waiting[cid] = result
    return out, stats


def file_jobs(files, since_ms, until_ms, agent_rule):
    """tokensplit.parallel jobs for plain Codex rollouts (no Isomux): agent "main" or the sub-agent's
    role, room = the project's directory name, who causes whom from the thread that spawned it."""
    metas = {f: header(f) for f in files}
    names = {str(m.get("id")): agent_name(m) for m in metas.values() if m.get("id")}
    jobs = []
    for f, m in metas.items():
        sub = is_sub(m)
        name = agent_name(m)
        parent = names.get(str(m.get("parent_thread_id") or ""), MAIN) if sub else None
        jobs.append((f, sub, root_id(m) or f, since_ms, until_ms, name, project_name(m), False, agent_rule(name),
                     parent, None))
    return jobs


def build_report(codex_dir=None, days=14, now=None, overrides=None, since=None, until=None, label=None, jobs=None):
    """Report dict (the same shape as the Isomux one) for a Codex home (experimental)."""
    from . import parallel
    from .attribute import Aggregator, window_bounds
    from .claude_code import classify_plain_prompt
    now, days, since_ms, until_ms = window_bounds(days, now, since, until)
    acc = Aggregator(overrides)
    files = []
    for f in rollout_files([codex_dir or default_dir()]):
        try:
            if os.path.getmtime(f) * 1000 < since_ms:
                continue
        except OSError:
            continue
        if not readable(f):
            acc.quality["codex_files_compressed_unread"] += 1
            continue
        files.append(f)
    acc.quality["sessions_total"] += len(files)
    parallel.run(acc, file_jobs(files, since_ms, until_ms, acc.agent_rule), classifier=classify_plain_prompt,
                 n_jobs=jobs)
    report = acc.result(now, days, since_ms, since, until, label)
    report["source"] = SOURCE
    report.pop("side_costs", None)  # Codex has no cost record: no tool side costs to show
    return report
