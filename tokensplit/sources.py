# SPDX-License-Identifier: Apache-2.0
"""Find and read Claude Code transcripts, and map sessions to Isomux agents. Read-only."""
import glob, json, os, re, sys, urllib.request


def claude_projects(home=None):
    home = home or os.path.expanduser("~")
    return glob.glob(os.path.join(home, ".isomux/provider-homes/*/claude/projects"))


def isomux_logs(home=None):
    home = home or os.path.expanduser("~")
    return os.path.join(home, ".isomux/logs")


def text_of(content):
    if isinstance(content, str):
        return content
    out = []
    for b in content or []:
        t = b.get("type")
        if t == "text":
            out.append(b.get("text", ""))
        elif t == "tool_result":
            c = b.get("content")
            out.append(c if isinstance(c, str) else json.dumps(c))
        elif t == "tool_use":
            out.append(json.dumps(b.get("input")))
    return "\n".join(out)


def load_agents(token):
    agents = {}
    def get(path):
        req = urllib.request.Request("http://localhost:4000" + path, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    try:
        for a in get("/agents?back=1"):
            if a.get("id"):
                agents[a["id"]] = {"name": a["name"], "room": a.get("roomName") or "Lobby", "room_id": a.get("roomId")}
        before = None
        while True:
            page = get("/agents?killed=1&limit=500" + (f"&before={before}" if before else ""))
            for a in page:
                # removed agents report the room they were in as lastRoomName (#21)
                room = a.get("lastRoomName") or a.get("roomName") or "?"
                agents.setdefault(a["id"], {"name": a["name"], "room": room + " (killed)",
                                            "room_id": a.get("lastRoomId") or a.get("roomId")})
            if len(page) < 500:
                break
            before = page[-1]["killedAt"]
    except Exception as e:
        print("warning: office API unavailable:", e, file=sys.stderr)
    return agents


def session_map(agents, logs_dir=None, only=None):
    """session id -> agent id, from Isomux log folders. Adds unknown agents to `agents`.

    With `only` (a set of agent ids), other agents' log folders are not opened at all (#19)."""
    logs_dir = logs_dir or isomux_logs()
    m = {}
    for d in glob.glob(os.path.join(logs_dir, "agent-*")):
        aid = os.path.basename(d)
        if only is not None and aid not in only:
            continue
        for f in glob.glob(os.path.join(d, "*.jsonl")):
            m[os.path.basename(f)[:-6]] = aid
        try:
            with open(os.path.join(d, "sessions.json")) as fh:
                for sid in json.load(fh):
                    m.setdefault(sid, aid)
        except Exception:
            pass
        if aid not in agents:
            name = aid
            try:
                with open(glob.glob(os.path.join(d, "*.jsonl"))[0]) as fh:
                    mm = re.search(r'Agent \\?"([^"\\]+)\\?" ready', fh.readline())
                    if mm:
                        name = mm.group(1)
            except Exception:
                pass
            agents[aid] = {"name": name, "room": "?"}
    return m


def transcript_files(projects):
    """[(path, is_subagent)] for every transcript under the given Claude projects dirs."""
    files = []
    for proj in projects:
        files += [(f, False) for f in glob.glob(os.path.join(proj, "*", "*.jsonl"))]
        files += [(f, True) for f in glob.glob(os.path.join(proj, "*", "*", "subagents", "*.jsonl"))]
    return files


def session_id(path, is_sub):
    return os.path.basename(os.path.dirname(os.path.dirname(path))) if is_sub else os.path.basename(path)[:-6]


def session_files(files, since_ms):
    """(path, is_sub, fresh) for the transcript files to read: those written since since_ms (fresh),
    and the older files of the same sessions, whose calls count only for side costs (the session's cost
    record covers its sub-agents' calls too)."""
    files = [(f, is_sub, os.path.getmtime(f) * 1000 >= since_ms) for f, is_sub in files]
    sids = {session_id(f, is_sub) for f, is_sub, fresh in files if fresh}
    return [(f, is_sub, fresh) for f, is_sub, fresh in files if fresh or session_id(f, is_sub) in sids]


_TYPE_FIRST = re.compile(r'^\{"type":"([^"]*)"')


def parse_lines(lines, types=None):
    """Parsed transcript lines. With `types`, a line that starts with {"type":"<other>" is skipped
    unparsed: Claude Code writes many such lines (API request logs, titles, queue operations)."""
    entries = []
    for line in lines:
        if types is not None:
            m = _TYPE_FIRST.match(line)
            if m and m.group(1) not in types:
                continue
        try:
            entries.append(json.loads(line))
        except Exception:
            pass
    return entries


def read_entries(path, types=None):
    """Every parsed line of a transcript (see parse_lines)."""
    with open(path) as fh:
        return parse_lines(fh, types)


def unmapped_info(path):
    """(info, housekeeping) for a session with no agent: Isomux chat summaries or unknown."""
    first = ""
    with open(path) as fh:
        for line in fh:
            if '"type":"user"' in line:
                try:
                    first = text_of(json.loads(line)["message"]["content"])
                except Exception:
                    pass
                break
    if first.startswith("<conversation>") or first.startswith("<summary_so_far>"):
        return {"name": "Isomux chat summaries", "room": "Isomux housekeeping"}, True
    return {"name": "Unmapped (scripts, schedules, deleted agents)", "room": "?"}, False
