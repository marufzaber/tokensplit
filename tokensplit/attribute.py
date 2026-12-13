# SPDX-License-Identifier: Apache-2.0
"""Split every model call's tokens and cost into buckets, and aggregate per office, room and agent."""
import collections, hashlib, json, os, re
from datetime import datetime, timezone

from .carry import fit_tokens_per_char, is_reset
from .classify import classify_prompt, classify_tool
from .pricing import BUILTIN, basis, cost, cost_parts
from .sidecosts import Session, summarize
from .waste import WasteTracker, input_json
from .pairs import cap_pairs
from .sources import (claude_projects, isomux_logs, load_agents, read_entries, session_files, session_id,
                      session_map, text_of, transcript_files, unmapped_info)

BUCKETS = ["work", "coordination", "coordination_carry", "base_overhead", "waste", "stall", "monitoring"]

STALL_CLUSTERS_MAX = 10
ENTRY_TYPES = frozenset(("user", "assistant", "cost-state"))  # the transcript lines parse_session reads
SENDER_FROM_PROMPT = "\x00from-prompt"  # a file job's sender: read it from each turn's prompt (tokensplit.parallel)
# What report.json may say about a repeated call: the tool name and, for shell commands, the program.
_PROGRAM = re.compile(r"^[A-Za-z0-9_.+-]{1,30}$")
_SKIP_WORDS = {"sleep", "until", "while", "for", "do", "done", "then", "if", "fi", "cd", "timeout", "!",
               "true", "false", "env", "exec", "time", "nohup"}
# Programs report.json may name. Anything else is "other", so a pasted key or path never gets through (#42).
KNOWN_PROGRAMS = frozenset("""
    git gh npm npx pnpm yarn bun deno node python python3 pip pip3 uv pytest tox make cmake cargo go rustc
    docker podman kubectl helm terraform curl wget ssh scp rsync ls cat head tail less grep rg find fd sed awk
    jq yq echo printf test sort uniq wc diff patch mkdir rmdir rm cp mv ln touch chmod chown tar gzip unzip zip
    sqlite3 psql mysql redis-cli systemctl journalctl ps pgrep pkill kill top df du free bash sh zsh source
    date sleep watch tmux xargs tee which file stat readlink realpath basename dirname gcc clang java mvn gradle
    ruby gem bundle php composer dotnet swift perl lsof netstat ss ping dig nslookup openssl base64 md5sum
    sha256sum ffmpeg convert pandoc latexmk code vim nano gsutil aws gcloud az firebase vercel netlify flyctl
""".split())
_MODEL_ID = re.compile(r"^[A-Za-z0-9<>._:@/\[\]-]{1,64}$")


def tool_what(b):
    """'Monitor', or 'Bash: gh' for a shell command: never the command's arguments or text."""
    name = b.get("name", "") or "?"
    if not _PROGRAM.match(name):
        name = "tool"
    if name != "Bash":
        return name
    cmd = str((b.get("input") or {}).get("command", ""))
    skip_next = False
    for word in re.split(r"[\s;|&()]+", cmd):
        if skip_next:
            skip_next = False
            continue
        if word == "cd":
            skip_next = True  # its argument is a path, not a program
            continue
        if not word or word in _SKIP_WORDS or "=" in word or word.isdigit() or word.startswith("-"):
            continue
        prog = word.rsplit("/", 1)[-1]
        return f"Bash: {prog}" if prog in KNOWN_PROGRAMS else "Bash: other"
    return "Bash"


def safe_model(model):
    return model if isinstance(model, str) and _MODEL_ID.match(model) else "other"


def _ts_ms(ts):
    """Milliseconds since the epoch for a transcript timestamp, 0 when unreadable."""
    try:
        return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return 0


class SessionParser:
    """Reads one transcript's entries in order (`feed`) and keeps what labelling needs: the calls,
    grouped into turns, the tool results, and the context counts behind carry and base overhead.

    `parse_session` feeds a whole file at once; `tokensplit watch` (tokensplit.live) feeds the lines
    appended since its last look. `prompt_classifier(text) -> (trigger, sender)` decides who started
    a turn (default: Isomux's message headers). `subagent_start` labels the file's first turn
    "subagent" whatever its prompt says."""

    def __init__(self, ov=None, prompt_classifier=None, subagent_start=False):
        self.ov = ov
        self.prompt_classifier = prompt_classifier or classify_prompt
        self.subagent_start = subagent_start
        self.results = {}  # tool_use_id -> (hash, failed, length, start of the text), for the waste rules
        self.calls, self.by_id = [], {}  # calls in order; message id -> call (deduped)
        self.cur_turn = {"trigger": "subagent" if subagent_start else "other", "sender": None, "calls": []}
        self.turns = [self.cur_turn]
        self.ctx_chars = {"coord": 0, "other": 0}   # characters in the conversation, by kind
        self.since_last = {"coord": 0, "other": 0}  # characters added since the previous call
        self.intervals = []                         # (characters added, input growth) between calls
        self.prev_input = None
        self.base = None
        self.cost_state = None  # the latest cost record
        self.cost_state_calls = 0     # how many calls came before it (the calls it covers)
        self.cost_state_ts = None     # ms of the last timestamped entry before it
        self.n_calls = 0
        self._last_ts = None          # the latest entry's timestamp text (parsed only for a cost record)

    def _add(self, kind, n):
        self.ctx_chars[kind] += n
        self.since_last[kind] += n

    def feed(self, e):
        """Read one transcript entry. Returns the call it started, if it started a new call."""
        t = e.get("type")
        msg = e.get("message") or {}
        if t == "cost-state":
            self.cost_state = e
            self.cost_state_calls = self.n_calls
            self.cost_state_ts = _ts_ms(self._last_ts) if self._last_ts else None
            return None
        if e.get("timestamp"):
            self._last_ts = e["timestamp"]
        if t == "user":
            c = msg.get("content")
            is_prompt = isinstance(c, str) or (isinstance(c, list) and any(b.get("type") == "text" for b in c)
                                               and not any(b.get("type") == "tool_result" for b in c))
            # the text only when it is needed: a list of tool results can be large
            txt = text_of(c) if is_prompt or not isinstance(c, list) else ""
            if is_prompt and not txt.startswith("Base directory for this skill"):
                # a source that knows who started the turn says so (tokensplit.codex, tokensplit.opencode)
                trig, sender = e["_trigger"] if e.get("_trigger") else self.prompt_classifier(txt)
                if self.subagent_start and not self.turns[-1]["calls"]:
                    trig = "subagent"
                self.cur_turn = {"trigger": trig, "sender": sender, "calls": [], "prompt_chars": len(txt)}
                self.turns.append(self.cur_turn)
                self._add("coord" if trig in ("agent", "handoff") else "other", len(txt))
            else:
                # tool results: origin follows the tool call that produced them
                for b in (c if isinstance(c, list) else []):
                    if b.get("type") == "tool_result":
                        tid = b.get("tool_use_id")
                        if "_result" in b:  # a source that does not load result text (tokensplit.opencode)
                            self.results[tid] = b["_result"]
                        else:
                            rc = b.get("content")
                            rs = rc if isinstance(rc, str) else json.dumps(rc)
                            # hash(): compared only within this session, in this process
                            self.results[tid] = (hash(rs), bool(b.get("is_error")), len(rs), rs[:1000])
                        origin = self.cur_turn.get("_tool_origin", {}).get(tid, "other")
                        self._add("coord" if origin == "coordination" else "other", self.results[tid][2])
                if isinstance(c, str) or not isinstance(c, list):
                    self._add("other", len(txt))
        elif t == "assistant" and msg.get("usage"):
            mid = msg.get("id") or e.get("uuid")
            call = self.by_id.get(mid)
            new = call is None
            if new:
                seq = self.n_calls
                ts_ms = _ts_ms(e.get("timestamp"))
                u = msg["usage"]
                input_all = (u.get("input_tokens", 0) or 0) + (u.get("cache_read_input_tokens", 0) or 0) + \
                            (u.get("cache_creation_input_tokens", 0) or 0)
                if self.base is None:
                    self.base = max(0, input_all - (self.cur_turn.get("prompt_chars", 0) // 4))
                if input_all:
                    if is_reset(self.prev_input, input_all):
                        self.ctx_chars.update(self.since_last)  # only what came after the last call is left
                    elif self.prev_input:
                        self.intervals.append((self.since_last["coord"] + self.since_last["other"],
                                               input_all - self.prev_input))
                    self.prev_input = input_all
                self.since_last.update(coord=0, other=0)
                call = {"id": mid, "ts": ts_ms, "model": msg.get("model"), "usage": u, "input_all": input_all,
                        "output": u.get("output_tokens", 0) or 0, "tools": [], "texts": 0,
                        "base": min(self.base, input_all), "coord_chars": self.ctx_chars["coord"],
                        "turn": self.cur_turn, "seq": seq}
                self.by_id[mid] = call
                self.calls.append(call)
                self.n_calls += 1
                self.cur_turn["calls"].append(call)
            else:
                call["usage"] = msg["usage"]
                call["output"] = msg["usage"].get("output_tokens", 0) or 0
            for b in msg.get("content") or []:
                if b.get("type") == "tool_use":
                    call["tools"].append(b)
                    lab = b["_label"] = classify_tool(b, self.ov)
                    self.cur_turn.setdefault("_tool_origin", {})[b.get("id")] = lab
                    # a source may give the input's length instead of its text (tokensplit.opencode)
                    n = b["_chars"] if "_chars" in b else len(input_json(b))
                    self._add("coord" if lab == "coordination" else "other", n)
                elif b.get("type") == "text":
                    n = b["_chars"] if "_chars" in b else len(b.get("text", ""))
                    call["texts"] += n
                    self._add("other", n)
            return call if new else None
        return None


def call_label(c):
    """A call's label from its own tools: work, coordination, mixed, monitoring or neutral."""
    labs = set(b["_label"] for b in c["tools"])
    if "mixed" in labs or ("work" in labs and "coordination" in labs):
        return "mixed"
    for lab in ("work", "coordination", "monitoring"):
        if lab in labs:
            return lab
    return "neutral"


def turn_labels(turn, calls=None):
    """Labels for the calls of a turn (default: all of them): a neutral call (text only, or only
    neutral tools) takes its label from the rest of the turn and from what started the turn."""
    labels = [call_label(c) for c in turn["calls"]]
    has_work = any(l in ("work", "mixed") for l in labels)
    has_coord = any(l in ("coordination", "mixed") for l in labels)
    out = []
    for c, lab in zip(turn["calls"], labels):
        if calls is not None and c not in calls:
            continue
        if lab == "neutral":
            trig = turn["trigger"]
            if has_work:
                lab = "work"
            elif has_coord or trig in ("agent", "handoff"):
                lab = "coordination"
            elif trig in ("self_reminder", "system", "other") and not has_work:
                lab = "monitoring"
            else:
                lab = "work"
        out.append(lab)
    return out


def mark_stall(c, lab):
    if lab == "stall":
        b = c["stall_tool"]
        c["stall_sig"] = hashlib.md5((b.get("name", "") + input_json(b)).encode()).hexdigest()
        c["stall_what"] = tool_what(b)


def call_record(c, lab, turn, tokens_per_char):
    """The record for one labelled call: its tokens and cost split into buckets."""
    parts = cost_parts(c["model"], c["usage"])
    cst = sum(parts) if parts else 0.0
    in_tok, out_tok = c["input_all"], c["output"]
    tot = in_tok + out_tok
    # split tokens
    split = dict.fromkeys(BUCKETS, 0.0)
    if lab in ("coordination", "monitoring"):
        split[lab] = tot
    else:
        base_t = c["base"]
        rest_in = max(0, in_tok - base_t)
        carry_t = min(rest_in, c["coord_chars"] * tokens_per_char)
        split["base_overhead"] = base_t
        split["coordination_carry"] = carry_t
        rem = rest_in - carry_t + out_tok
        if lab == "mixed":
            split["work"] += rem / 2; split["coordination"] += rem / 2
        else:
            split[lab] += rem
    # split cost proportionally: output cost to label, input cost by token share
    in_cost = parts[0] if parts else 0.0
    csplit = dict.fromkeys(BUCKETS, 0.0)
    if lab in ("coordination", "monitoring"):
        csplit[lab] = cst
    else:
        for k in ("base_overhead", "coordination_carry"):
            csplit[k] = in_cost * (split[k] / in_tok) if in_tok else 0
        remc = cst - csplit["base_overhead"] - csplit["coordination_carry"]
        if lab == "mixed":
            csplit["work"] += remc / 2; csplit["coordination"] += remc / 2
        else:
            csplit[lab] = remc
    return {"ts": c["ts"], "model": c["model"], "label": lab, "trigger": turn["trigger"],
            "sender": turn["sender"], "tokens": split, "cost": csplit, "priced": parts is not None,
            "stall_sig": c.get("stall_sig") if lab == "stall" else None, "stall_what": c.get("stall_what"),
            "waste_rules": c.get("waste_rules", []),
            "desc": "; ".join(b.get("name", "") for b in c["tools"]) or "(text only)"}  # tool names only


def parse_session(path, since_ms, is_sub=False, ov=None, until_ms=None, totals=None, prompt_classifier=None,
                  subagent_start=None, entries=None):
    """Yield per-call records: dict(ts, model, cost, input_all, output, label parts...).
    `totals` (a sidecosts.Session), if given, also collects every call and the cost record.
    `prompt_classifier(text) -> (trigger, sender)` decides who started a turn; the default reads
    Isomux's message headers (classify_prompt).
    `subagent_start` (default: is_sub) labels the file's first turn "subagent" whatever its prompt
    says; agent-team teammates are sub-agent files whose first prompt is a classifiable message.
    `entries` (already parsed, in Claude Code's shape) replaces reading `path` (tokensplit.codex,
    tokensplit.opencode)."""
    p = SessionParser(ov, prompt_classifier, is_sub if subagent_start is None else subagent_start)
    for e in (read_entries(path, ENTRY_TYPES) if entries is None else entries):
        p.feed(e)
    if totals is not None and not is_sub:
        totals.set_state(p.cost_state, p.cost_state_ts)

    tokens_per_char, _ = fit_tokens_per_char(p.intervals)

    # label calls, then waste / stall: repeats with nothing changed in between (see waste.py)
    tracker = WasteTracker()
    final = []
    for turn in p.turns:
        for c, lab in zip(turn["calls"], turn_labels(turn)):
            lab = tracker.label(c, lab, p.results)
            mark_stall(c, lab)
            final.append((c, lab, turn))

    for i, (c, lab, turn) in enumerate(final):  # in call order
        in_window = not (c["ts"] < since_ms or (until_ms is not None and c["ts"] >= until_ms))
        if totals is not None:
            builtin = cost(c["model"], c["usage"], BUILTIN) or 0.0
            if is_sub:  # covered by the main file's record if it ran before it (decided at the end)
                totals.add_sub_call(c["ts"], c["model"], c["usage"], builtin, in_window)
            else:
                totals.add_call(c["model"], c["usage"], builtin, in_window, covered=i < p.cost_state_calls)
        if not in_window:
            continue
        if ov is not None:
            for b in c["tools"]:
                ov.hits.update(ov.matched_rules(b))
        yield call_record(c, lab, turn, tokens_per_char)


def force_bucket(rec, bucket):
    """Move all of a call record's tokens and cost into one bucket."""
    tot_t = sum(rec["tokens"].values()); tot_c = sum(rec["cost"].values())
    rec["tokens"] = dict.fromkeys(BUCKETS, 0.0); rec["cost"] = dict.fromkeys(BUCKETS, 0.0)
    rec["tokens"][bucket] = tot_t; rec["cost"][bucket] = tot_c


class ScopeError(Exception):
    """--scope mine cannot be applied (no agents from the office API)."""


SCOPES = ("mine", "all")


def build_report(days=14, token=None, home=None, agents=None, now=None, overrides=None,
                 since=None, until=None, label=None, scope="all", jobs=None):
    """Read transcripts and return the report dict (the same structure as report.json).

    `overrides` (tokensplit.overrides.Overrides) applies user rules; the report then has an
    "overrides" entry with per-rule hit counts.

    The window is [since, until): `since` defaults to `days` before `until`, `until` to now.
    With an explicit since/until the report gets a "window" entry (ISO times and `label`).

    `jobs` is the number of worker processes (default: CPU count, at most 8; 1 reads every file here).

    `scope="mine"` keeps only sessions of agents the office API returns for the caller's token
    (live agents in the manager's rooms, and killed agents the manager spawned). Every other
    session, including unmapped and housekeeping ones, is skipped before it is read and counted
    in quality.sessions_out_of_scope. `scope="all"` reads every transcript on the machine (#19)."""
    if scope not in SCOPES:
        raise ScopeError(f"unknown scope {scope!r}")
    if agents is None:
        agents = load_agents(os.environ.get("ISOMUX_AGENT_TOKEN", "") if token is None else token)
    in_scope = None
    if scope == "mine":
        in_scope = set(agents)  # before session_map adds agents found only in the logs
        if not in_scope:
            raise ScopeError("--scope mine needs the office API (set ISOMUX_AGENT_TOKEN); "
                             "office owners can use --scope all")
    smap = session_map(agents, isomux_logs(home), only=in_scope)
    now, days, since_ms, until_ms = window_bounds(days, now, since, until)
    acc = Aggregator(overrides)
    if in_scope is not None:
        acc.quality["sessions_out_of_scope"] = 0
    work = []  # one job per transcript file (tokensplit.parallel)
    for f, is_sub, fresh in session_files(transcript_files(claude_projects(home)), since_ms):
        aid = smap.get(session_id(f, is_sub))
        if in_scope is not None and aid not in in_scope:
            if fresh:
                acc.quality["sessions_out_of_scope"] += 1  # skipped unread: not the caller's agent
            continue
        job = isomux_job(f, is_sub, aid, agents, since_ms, until_ms, acc.agent_rule)
        work.append(job)
        if not fresh:  # an older file of a session in the window: for its side costs only
            continue
        acc.quality["sessions_total"] += 1
        if not aid:
            acc.quality["sessions_unmapped"] += 1
            if job[7]:
                acc.quality["sessions_housekeeping"] += 1
    work += codex_jobs(home, smap, agents, in_scope, since_ms, until_ms, acc)
    from . import opencode, parallel  # here: parallel imports this module
    with opencode.Snapshot() as snap:  # copies of busy OpenCode databases live until the jobs are read
        work += opencode_jobs(home, smap, agents, in_scope, since_ms, until_ms, acc, snap)
        parallel.run(acc, work, senders={k: v["name"] for k, v in agents.items()}, n_jobs=jobs)
    return acc.result(now, days, since_ms, since, until, label)


def codex_jobs(home, smap, agents, in_scope, since_ms, until_ms, acc):
    """Jobs for the office's Codex rollouts (experimental, #114). Isomux names a Codex agent's session
    by its root thread id, so a thread maps to its agent the way a Claude session does; a sub-agent's
    thread counts for the agent that runs it."""
    from . import codex
    work = []
    for f in codex.rollout_files(codex.office_homes(home)):
        try:
            if os.path.getmtime(f) * 1000 < since_ms:
                continue
        except OSError:
            continue
        meta = codex.header(f)
        aid = smap.get(codex.root_id(meta))
        if in_scope is not None and aid not in in_scope:
            acc.quality["sessions_out_of_scope"] += 1
            continue
        if not codex.readable(f):
            acc.quality["codex_files_compressed_unread"] += 1
            continue
        info = agents.get(aid) if aid else {"name": UNMAPPED, "room": "?"}
        acc.quality["sessions_total"] += 1
        if not aid:
            acc.quality["sessions_unmapped"] += 1
        work.append((f, codex.is_sub(meta), codex.root_id(meta) or f, since_ms, until_ms, info["name"],
                     info["room"], False, acc.agent_rule(info["name"], aid), SENDER_FROM_PROMPT, None))
    return work


def opencode_jobs(home, smap, agents, in_scope, since_ms, until_ms, acc, snap):
    """Jobs for the office's OpenCode sessions (experimental, #118). Isomux names an OpenCode agent's
    log by its session id, so a session maps to its agent the way a Claude session does; a sub-agent's
    session counts for the agent whose session spawned it."""
    from . import opencode
    work = []
    for db, s, all_sessions in opencode.collect(opencode.office_dbs(home), snap, since_ms, acc.quality):
        root = opencode.root_of(s["id"], all_sessions)
        aid = smap.get(root)
        if in_scope is not None and aid not in in_scope:
            acc.quality["sessions_out_of_scope"] += 1
            continue
        info = agents.get(aid) if aid else {"name": UNMAPPED, "room": "?"}
        acc.quality["sessions_total"] += 1
        if not aid:
            acc.quality["sessions_unmapped"] += 1
        work.append((opencode.job_path(db, s), bool(s["parent"]), root, since_ms, until_ms, info["name"],
                     info["room"], False, acc.agent_rule(info["name"], aid), SENDER_FROM_PROMPT, None))
    return work


UNMAPPED = "Unmapped (scripts, schedules, deleted agents)"


def isomux_job(f, is_sub, aid, agents, since_ms, until_ms, agent_rule):
    """The tokensplit.parallel job for one office transcript of agent `aid` (None: unmapped)."""
    housekeeping = False
    if not aid:
        info, housekeeping = unmapped_info(f)
    else:
        info = agents.get(aid)
    return (f, is_sub, session_id(f, is_sub), since_ms, until_ms, info["name"], info["room"],
            housekeeping, agent_rule(info["name"], aid), SENDER_FROM_PROMPT, None)


def turn_sender(rec, name, fixed_sender, senders):
    """Who started the turn of call record `rec` of agent `name`, for who causes whom: the message's
    sender (mapped through `senders`) with SENDER_FROM_PROMPT, else a teammate's message or the
    agent that spawned the file (`fixed_sender`)."""
    from_msg = rec["sender"] if rec["trigger"] == "agent" else None
    if fixed_sender == SENDER_FROM_PROMPT:
        return senders.get(from_msg, from_msg) if from_msg else None
    return from_msg if from_msg and from_msg != name else fixed_sender


def window_bounds(days, now, since, until):
    """(now, days, since_ms, until_ms) for the window [since, until); since defaults to days before until."""
    now = now or datetime.now(timezone.utc)
    end = until or now
    since_ms = int(since.timestamp() * 1000) if since else int(end.timestamp() * 1000) - days * 86400000
    until_ms = int(until.timestamp() * 1000) if until else None
    if since:
        span = (end - since).total_seconds() / 86400
        days = int(span) if span == int(span) else round(span, 1)
    return now, days, since_ms, until_ms


def _new_group():
    return {"tokens": dict.fromkeys(BUCKETS, 0.0), "cost": dict.fromkeys(BUCKETS, 0.0), "calls": 0}


def _add_buckets(dst, src):
    for b in BUCKETS:
        dst[b] += src[b]


class Aggregator:
    """Sums call records into the report: office/room/agent groups, pairs, quality, stall clusters,
    side costs. Shared by every transcript source (Isomux office, plain Claude Code)."""

    def __init__(self, overrides=None):
        self.overrides = overrides
        # sums per (agent, room); the office and room groups are added up from these in result()
        self.agents = collections.defaultdict(_new_group)
        self.pairs = collections.defaultdict(lambda: {"cost": 0.0, "tokens": 0.0})
        self.quality = collections.Counter()
        self.quality["sessions_housekeeping"] = 0  # always reported, so 0 reads as "none", not "not counted"
        self.unpriced_models = collections.Counter()
        self.stalls = {}
        self.sessions = {}  # session id -> sidecosts.Session

    def agent_rule(self, name, aid=None):
        return self.overrides.agent_bucket(name, aid) if self.overrides is not None else None

    def session_totals(self, sid):
        """The sidecosts.Session collecting every call of session `sid` (main file and sub-agents)."""
        return self.sessions.setdefault(sid, Session())

    def add(self, rec, name, room, housekeeping=False, agent_rule=None, sender=None):
        """Add one call record for agent `name` in `room`; `sender` is the agent whose message
        started the turn (who causes whom)."""
        if housekeeping:
            force_bucket(rec, "monitoring")
        if agent_rule:
            force_bucket(rec, agent_rule[1])
            self.overrides.hits["agents:" + agent_rule[0]] += 1
        self.quality["calls"] += 1
        # Zero-token calls (Claude Code's "<synthetic>" error messages) cost nothing either way.
        if not rec["priced"] and sum(rec["tokens"].values()) > 0:
            self.quality["calls_unpriced"] += 1
            self.unpriced_models[safe_model(rec["model"])] += 1
        agent_key = name + " | " + room
        if rec["stall_sig"] and not housekeeping and not agent_rule:
            cl = self.stalls.setdefault((agent_key, rec["stall_sig"]),
                                        {"agent": agent_key, "what": rec["stall_what"], "count": 0, "cost": 0.0})
            cl["count"] += 1
            cl["cost"] += rec["cost"]["stall"]
        g = self.agents[(name, room)]
        g["calls"] += 1
        _add_buckets(g["tokens"], rec["tokens"])
        _add_buckets(g["cost"], rec["cost"])
        if sender:
            pk = sender + " -> " + name
            self.pairs[pk]["cost"] += sum(rec["cost"].values())
            self.pairs[pk]["tokens"] += sum(rec["tokens"].values())

    def groups(self):
        """office, room:<room> and agent:<name> | <room> groups. The office group is always there,
        with zero buckets, even for a window with no calls."""
        out = {"office": _new_group()}
        for (name, room), g in self.agents.items():
            for key in ("office", "room:" + room):
                total = out.get(key) or out.setdefault(key, _new_group())
                total["calls"] += g["calls"]
                _add_buckets(total["tokens"], g["tokens"])
                _add_buckets(total["cost"], g["cost"])
        for (name, room), g in self.agents.items():
            out["agent:" + name + " | " + room] = g
        return out

    def partial(self):
        """Everything added so far as plain, picklable data (for another process's merge())."""
        return {"agents": dict(self.agents), "pairs": dict(self.pairs),
                "quality": dict(self.quality), "unpriced": dict(self.unpriced_models), "stalls": self.stalls,
                "sessions": self.sessions, "hits": dict(self.overrides.hits) if self.overrides is not None else {}}

    def merge(self, p):
        """Add a partial() from another Aggregator (e.g. one file read in a worker process)."""
        for k, g in p["agents"].items():
            mine = self.agents[k]
            mine["calls"] += g["calls"]
            _add_buckets(mine["tokens"], g["tokens"])
            _add_buckets(mine["cost"], g["cost"])
        for k, v in p["pairs"].items():
            mine = self.pairs[k]
            mine["cost"] += v["cost"]
            mine["tokens"] += v["tokens"]
        self.quality.update(p["quality"])
        self.unpriced_models.update(p["unpriced"])
        for key, cl in p["stalls"].items():
            mine = self.stalls.setdefault(key, {"agent": cl["agent"], "what": cl["what"], "count": 0, "cost": 0.0})
            mine["count"] += cl["count"]
            mine["cost"] += cl["cost"]
        for sid, sess in p["sessions"].items():
            if sid in self.sessions:
                self.sessions[sid].merge(sess)
            else:
                self.sessions[sid] = sess
        if self.overrides is not None:
            self.overrides.hits.update(p["hits"])

    def result(self, now, days, since_ms, since=None, until=None, label=None):
        quality = dict(self.quality)
        if self.unpriced_models:
            quality["unpriced_models"] = dict(self.unpriced_models)
        res = {"generated": now.isoformat(), "days": days, "quality": quality, "prices": basis(),
               "side_costs": summarize(self.sessions, BUILTIN.get("web_search_per_1k", 0)),
               "groups": self.groups(), "pairs": cap_pairs(self.pairs)}
        clusters = sorted((c for c in self.stalls.values() if c["cost"] > 0),
                          key=lambda c: (-c["cost"], c["agent"], c["what"]))
        if clusters:
            res["stall_clusters"] = clusters[:STALL_CLUSTERS_MAX]
        if self.overrides is not None:
            res["overrides"] = self.overrides.summary()
        if since or until:
            res["window"] = {"since": datetime.fromtimestamp(since_ms / 1000, timezone.utc).isoformat(),
                             "until": until.isoformat() if until else None, "label": label}
        return res


def write_json(report, path):
    with open(path, "w") as fh:
        json.dump(report, fh, indent=1, default=list)
