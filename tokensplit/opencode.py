# SPDX-License-Identifier: Apache-2.0
"""Source: OpenCode sessions (experimental, #118). Read-only.

OpenCode keeps its sessions in a SQLite database ($XDG_DATA_HOME/opencode, default
~/.local/share/opencode; 2.x names it opencode-v2.db). In an Isomux office, each profile has one:
~/.isomux/opencode/profiles/*/data/opencode/opencode*.db, and Isomux names an agent's log after the
OpenCode session id (ses_...), so a session maps to its agent the way a Claude session does.

Two shapes, read with the same rules (sst/opencode, packages/core/src/session):
  2.x  session_v2, session_message (one row per step: an assistant row is one model call, with
       tokens and cost), session_part (assistant content kept apart from its row; merged first, as
       OpenCode's history.withParts does). A forked session copies its parent's rows up to the fork:
       rows older than the fork itself are skipped, as OpenCode's own stats skip them.
  1.x  session, message, part: an assistant message holds several steps, each closed by a
       `step-finish` part with that step's tokens; each step is one model call. Read only for
       sessions that are not also in a 2.x table (OpenCode migrates 1.x sessions into 2.x).
Usage: `input` excludes cached tokens; `cache.read` and `cache.write` are apart; output is
`output` + `reasoning`.

Privacy and memory (the lead's conditions on #118):
  - nothing is ever written under OpenCode's folder, and OpenCode is never locked. A plain read-only
    open (`mode=ro`) is not enough for a WAL database (OpenCode's): it creates the -wal and -shm files
    when they are missing, and writes its read marks into -shm when they exist. So a WAL database
    whose -wal is empty (everything is in the main file) is read in place as immutable (no lock, no
    file opened but the database); one whose -wal holds data is copied, with its -wal, to a temporary
    folder and the copy is read, then deleted. A rollback-journal database is read with `mode=ro`
    (a shared lock, no write), or copied when it has a hot journal or is busy.
  - only the fields labelling needs are read, with SQLite's JSON functions: ids, tool names, token
    counts, timestamps, the prompt that starts a turn (who started it), a shell command (its program,
    as for Claude Code) and the first 1000 characters of a failed tool's error (a transient error is
    never waste). Any other tool input and every tool result stays inside SQLite: the waste rules get
    its length and a per-session id that only says whether two inputs (or results) are the same.
  - no table but the session ones is opened (the database also holds OpenCode's account tokens).
"""
import contextlib, glob, hashlib, os, pathlib, re, shutil, sqlite3, tempfile, time
from datetime import datetime, timezone

MAIN = "main"
SUBAGENT = "sub-agent"
SOURCE = "opencode"
JOB = "opencode-session:"            # tokensplit.parallel job paths: JOB + version + ":" + session id + "@" + db
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.:+-]{0,39}$")
ERROR_CHARS = 1000

# OpenCode tool -> the Claude Code tool with the same meaning, so the same rules apply (tokensplit.classify,
# tokensplit.waste). 2.x renamed a few: shell (1.x bash), subagent (1.x task); read/edit/write take `path`
# (1.x filePath). Others keep their name (classify lists them).
TOOLS = {"shell": "Bash", "bash": "Bash", "read": "Read", "edit": "Edit", "multiedit": "MultiEdit",
         "write": "Write", "glob": "Glob", "grep": "Grep", "webfetch": "WebFetch", "websearch": "WebSearch",
         "todowrite": "TodoWrite", "skill": "Skill", "subagent": "Task", "task": "Task"}
SHELL = ("shell", "bash")


def default_dir():
    """Where OpenCode keeps its database: $XDG_DATA_HOME/opencode, else ~/.local/share/opencode."""
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "opencode")


def office_dbs(home=None):
    """The OpenCode databases of an Isomux office: one per profile."""
    home = home or os.path.expanduser("~")
    return sorted(glob.glob(os.path.join(home, ".isomux", "opencode", "profiles", "*", "data", "opencode",
                                         "opencode*.db")))


def find_dbs(path):
    """The OpenCode databases at `path`: the file itself, or the opencode*.db files in a folder."""
    path = os.path.expanduser(path)
    if os.path.isfile(path):
        return [path]
    return sorted(glob.glob(os.path.join(path, "opencode*.db")))


# --- opening a database without touching OpenCode's folder ----------------------------------------

IMMUTABLE, READ_ONLY, COPY = "immutable", "ro", "copy"


def connect(path, mode):
    """A read-only connection. IMMUTABLE and READ_ONLY open OpenCode's own file (see the module
    docstring); COPY opens our temporary copy."""
    uri = pathlib.Path(os.path.abspath(path)).as_uri() + "?mode=ro" + ("&immutable=1" if mode == IMMUTABLE else "")
    con = sqlite3.connect(uri, uri=True, timeout=1.0)
    con.execute("PRAGMA query_only = 1")
    return con


def _wal(path):
    """True when the database header says WAL (bytes 18 and 19 are 2)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(20)
    except OSError:
        return False
    return len(head) == 20 and head[18] == 2 and head[19] == 2


def in_place_mode(path):
    """IMMUTABLE or READ_ONLY when the database can be read where it is without writing next to it
    or locking OpenCode out, else None (copy it): see the module docstring."""
    if _wal(path):
        try:
            if os.path.getsize(path + "-wal") > 0:
                return None   # recent rows are only in the -wal: an immutable read would miss them
        except OSError:
            pass              # no -wal: everything is in the main file
        mode = IMMUTABLE
    elif os.path.exists(path + "-journal"):
        return None           # a write in progress (or a crash): only a copy is safe to read
    else:
        mode = READ_ONLY
    try:
        with contextlib.closing(connect(path, mode)) as con:
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return mode
    except sqlite3.Error:
        return None


COPY_TRIES = 5        # copies of a database that keeps changing, before giving up on it
COPY_PAUSE = 0.02     # seconds between them, for a burst of writes to settle


def _stamp(db):
    """(size, modification time) of the database and its -wal, None for a missing file."""
    out = []
    for p in (db, db + "-wal"):
        try:
            st = os.stat(p)
            out.append((st.st_size, st.st_mtime_ns))
        except OSError:
            out.append(None)
    return out


class Snapshot:
    """Opens each database in place when that is safe, else copies it to a temporary folder (deleted
    by close()). open(db) gives (path to open, mode), or None when the database cannot be read."""

    def __init__(self):
        self.tmp = None
        self.opened = {}   # db -> (path to open, mode) or None
        self.copies = 0
        self.recopies = 0     # copies made again because the database changed while it was copied
        self.unsettled = set()  # databases that changed during every copy: not read (OpenCode busy)

    def open(self, db):
        if db in self.opened:
            return self.opened[db]
        mode = in_place_mode(db)
        if mode:
            self.opened[db] = (db, mode)
            return self.opened[db]
        try:
            if self.tmp is None:
                self.tmp = tempfile.mkdtemp(prefix="tokensplit-opencode-")
            dest = os.path.join(self.tmp, f"{len(self.opened)}-{os.path.basename(db)}")
            # the database and its -wal are two copies: a checkpoint between them would pair a newer
            # database with an older -wal (or the reverse). Copy again when either changed; a copy that
            # never settles is not read at all: rows from two moments could look whole.
            for attempt in range(COPY_TRIES):
                if attempt:
                    self.recopies += 1
                    time.sleep(COPY_PAUSE)
                before = _stamp(db)
                shutil.copyfile(db, dest)
                if os.path.exists(db + "-wal"):
                    shutil.copyfile(db + "-wal", dest + "-wal")
                elif os.path.exists(dest + "-wal"):
                    os.remove(dest + "-wal")   # our own copy from the try before
                if _stamp(db) == before:
                    break
            else:
                self.unsettled.add(db)
                self.opened[db] = None
                return None
            self.copies += 1
            with contextlib.closing(connect(dest, COPY)) as con:
                con.execute("SELECT count(*) FROM sqlite_master").fetchone()
            self.opened[db] = (dest, COPY)
        except (OSError, sqlite3.Error):
            self.opened[db] = None
        return self.opened[db]

    def close(self):
        if self.tmp is not None:
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.tmp = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _tables(con):
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(con, table):
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


# --- sessions -------------------------------------------------------------------------------------

def sessions(con):
    """{id: session} for every session in an open database: version (2 or 1), parent, fork, agent,
    directory, created and updated (ms). 1.x sessions also in the 2.x table are left out."""
    tables, out = _tables(con), {}
    if {"session_v2", "session_message"} <= tables:
        cols = _columns(con, "session_v2")
        fork = "fork_session_id" if "fork_session_id" in cols else "NULL"
        agent = "agent" if "agent" in cols else "NULL"
        for sid, parent, frk, ag, d, created, updated in con.execute(
                f"SELECT id, parent_id, {fork}, {agent}, directory, time_created, time_updated FROM session_v2"):
            out[sid] = {"id": sid, "version": 2, "parent": parent, "fork": frk, "agent": ag, "directory": d,
                        "created": created or 0, "updated": updated or 0}
        # a session's latest row, in case its own time_updated lags behind (a window keeps the session)
        for sid, last in con.execute("SELECT session_id, max(time_created) FROM session_message GROUP BY session_id"):
            if sid in out:
                out[sid]["updated"] = max(out[sid]["updated"], last or 0)
    if {"session", "message", "part"} <= tables:
        cols = _columns(con, "session")
        parent = "parent_id" if "parent_id" in cols else "NULL"
        d = "directory" if "directory" in cols else "NULL"
        for sid, par, dr, created, updated in con.execute(
                f"SELECT id, {parent}, {d}, time_created, time_updated FROM session"):
            if sid not in out:
                out[sid] = {"id": sid, "version": 1, "parent": par, "fork": None, "agent": None, "directory": dr,
                            "created": created or 0, "updated": updated or 0}
        ids = [s for s, v in out.items() if v["version"] == 1]
        if ids:  # a 1.x sub-agent's name is its assistant messages' agent
            for sid, last in con.execute("SELECT session_id, max(time_created) FROM message GROUP BY session_id"):
                if sid in out and out[sid]["version"] == 1:
                    out[sid]["updated"] = max(out[sid]["updated"], last or 0)
            for sid, ag in con.execute(
                    "SELECT session_id, min(coalesce(json_extract(data, '$.agent'), json_extract(data, '$.mode'))) "
                    "FROM message WHERE json_valid(data) AND json_extract(data, '$.role') = 'assistant' "
                    "GROUP BY session_id"):
                if sid in out and out[sid]["version"] == 1:
                    out[sid]["agent"] = ag
    return out


def root_of(sid, all_sessions):
    """The session at the top of `sid`'s parent chain (a sub-agent's root)."""
    seen = set()
    while sid in all_sessions and all_sessions[sid]["parent"] and sid not in seen:
        seen.add(sid)
        sid = all_sessions[sid]["parent"]
    return sid


def name_of(value, fallback):
    value = str(value or "").strip()
    return value if _NAME.match(value) else fallback


def project_name(session):
    return name_of(os.path.basename(str(session.get("directory") or "").rstrip("/")), "?")


def job_path(db, session):
    return f"{JOB}{session['version']}:{session['id']}@{db}"


def is_job(path):
    return isinstance(path, str) and path.startswith(JOB)


def split_job(path):
    """(version, session id, database path to open, mode) for a job path."""
    rest = path[len(JOB):]
    version, rest = rest.split(":", 1)
    sid, rest = rest.split("@", 1)
    mode, db = rest.split(":", 1)
    return int(version), sid, db, mode


def job_db(opened):
    """The database part of a job path, for Snapshot.open's result: mode:path."""
    path, mode = opened
    return f"{mode}:{path}"


# --- one session's rows, in Claude Code's transcript shape ------------------------------------------

def _iso(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _num(v):
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def usage(inp, out, reasoning, cache_read, cache_write):
    """Claude-shaped usage from OpenCode's token counts (input excludes cached tokens)."""
    return {"input_tokens": _num(inp), "cache_read_input_tokens": _num(cache_read),
            "cache_creation_input_tokens": _num(cache_write), "output_tokens": _num(out) + _num(reasoning)}


def _digest(sid, kind, rank):
    """An opaque stand-in for a text the reader does not load: equal within a session for equal texts."""
    return hashlib.sha256(f"{sid}\x00{kind}\x00{rank}".encode()).hexdigest()


# One row per tool call, computed inside SQLite (see the module docstring). `t` gives (seq, src, ord, id, v):
# the call's position and its JSON. The ranks are per session: equal texts, equal ranks.
_TOOL_COLUMNS = """
  SELECT seq, src, ord, id, name, status, t_created, command, read_rank, read_growing, read_offset, read_limit,
         url_rank, query_rank, in_len,
         dense_rank() OVER (ORDER BY name, input) AS in_rank,
         length(result) AS out_len,
         dense_rank() OVER (ORDER BY result) AS out_rank,
         error
  FROM (SELECT seq, src, ord, id, name, status, t_created, input, result, in_len, error,
               CASE WHEN name IN ('shell', 'bash') THEN command END AS command,
               CASE WHEN name = 'read' THEN dense_rank() OVER (ORDER BY path) END AS read_rank,
               CASE WHEN name = 'read' THEN (path LIKE '%.log' OR path LIKE '%.out' OR path LIKE '%.output'
                                             OR path LIKE '%/tasks/%') END AS read_growing,
               CASE WHEN name = 'read' THEN offset_ END AS read_offset,
               CASE WHEN name = 'read' THEN limit_ END AS read_limit,
               CASE WHEN name = 'webfetch' THEN dense_rank() OVER (ORDER BY url) END AS url_rank,
               CASE WHEN name = 'websearch' THEN dense_rank() OVER (ORDER BY lower(trim(query))) END AS query_rank
        FROM ({fields}))
  ORDER BY seq, src, ord
"""

_V2_FIELDS = """
  SELECT seq, src, ord, coalesce(json_extract(v, '$.id'), cid) AS id, json_extract(v, '$.name') AS name,
         json_extract(v, '$.state.status') AS status,
         coalesce(json_extract(v, '$.time.completed'), json_extract(v, '$.time.created')) AS t_created,
         json_extract(v, '$.state.input') AS input, length(json_extract(v, '$.state.input')) AS in_len,
         json_extract(v, '$.state.input.command') AS command,
         coalesce(json_extract(v, '$.state.input.path'), json_extract(v, '$.state.input.filePath')) AS path,
         json_extract(v, '$.state.input.offset') AS offset_, json_extract(v, '$.state.input.limit') AS limit_,
         json_extract(v, '$.state.input.url') AS url, json_extract(v, '$.state.input.query') AS query,
         CASE WHEN json_extract(v, '$.state.status') IN ('completed', 'error')
              THEN coalesce(json_extract(v, '$.state.content'), json_extract(v, '$.state.error')) END AS result,
         CASE WHEN json_extract(v, '$.state.status') = 'error'
              THEN substr(coalesce(json_extract(v, '$.state.error.message'), json_extract(v, '$.state.error'),
                                   json_extract(v, '$.state.content')), 1, {err}) END AS error
  FROM (SELECT m.seq AS seq, 0 AS src, p.ordinal AS ord, p.call_id AS cid, p.data AS v
          FROM session_part p JOIN m ON p.message_id = m.id
         WHERE p.session_id = :sid AND p.type = 'tool' AND json_valid(p.data)
        UNION ALL
        SELECT m.seq, 1, CAST(j.key AS INTEGER), NULL, j.value
          FROM m, json_each(m.data, '$.content') AS j
         WHERE j.type = 'object' AND json_extract(j.value, '$.type') = 'tool')
"""

_V1_FIELDS = """
  SELECT 0 AS seq, 0 AS src, p.rowid AS ord, json_extract(p.data, '$.callID') AS id,
         json_extract(p.data, '$.tool') AS name, json_extract(p.data, '$.state.status') AS status,
         coalesce(json_extract(p.data, '$.state.time.end'), json_extract(p.data, '$.state.time.start')) AS t_created,
         json_extract(p.data, '$.state.input') AS input, length(json_extract(p.data, '$.state.input')) AS in_len,
         json_extract(p.data, '$.state.input.command') AS command,
         coalesce(json_extract(p.data, '$.state.input.filePath'), json_extract(p.data, '$.state.input.path')) AS path,
         json_extract(p.data, '$.state.input.offset') AS offset_, json_extract(p.data, '$.state.input.limit') AS limit_,
         json_extract(p.data, '$.state.input.url') AS url, json_extract(p.data, '$.state.input.query') AS query,
         CASE WHEN json_extract(p.data, '$.state.status') = 'completed' THEN json_extract(p.data, '$.state.output')
              WHEN json_extract(p.data, '$.state.status') = 'error' THEN json_extract(p.data, '$.state.error') END
           AS result,
         CASE WHEN json_extract(p.data, '$.state.status') = 'error'
              THEN substr(json_extract(p.data, '$.state.error'), 1, {err}) END AS error
  FROM part p
  WHERE p.session_id = :sid AND json_valid(p.data) AND json_extract(p.data, '$.type') = 'tool'
"""


def _tool_rows(con, sql, params):
    """{key: tool row dict} for one session's tool calls (key: (seq, src, ord) or the part's rowid)."""
    out = {}
    for r in con.execute(sql, params):
        (seq, src, ord_, tid, name, status, t_created, command, read_rank, growing, offset, limit, url_rank,
         query_rank, in_len, in_rank, out_len, out_rank, error) = r
        out[(seq, src, ord_)] = {"id": tid, "name": name, "status": status, "ts": t_created, "command": command,
                                 "read": (read_rank, growing, offset, limit), "url": url_rank, "query": query_rank,
                                 "in_len": in_len or 0, "in_rank": in_rank, "out_len": out_len,
                                 "out_rank": out_rank, "error": error}
    return out


def _tool_block(sid, t, n):
    """(tool_use block, tool_result block or None) in Claude Code's shape for one tool row."""
    raw = str(t["name"] or "tool")
    name = TOOLS.get(raw, raw)
    tid = str(t["id"] or f"opencode-tool-{n}")
    if raw in SHELL:
        inp = {"command": str(t["command"] or "")}
    elif raw == "read":
        rank, growing, offset, limit = t["read"]
        inp = {"file_path": _digest(sid, "path", rank) + (".log" if growing else "")}
        inp.update({k: v for k, v in (("offset", offset), ("limit", limit)) if v})
    elif raw == "webfetch":
        inp = {"url": _digest(sid, "url", t["url"])}
    elif raw == "websearch":
        inp = {"query": _digest(sid, "query", t["query"])}
    else:
        inp = {"input": _digest(sid, "input", t["in_rank"])}
    use = {"type": "tool_use", "id": tid, "name": name, "input": inp, "_chars": t["in_len"]}
    if t["status"] not in ("completed", "error"):
        return use, None
    failed = t["status"] == "error"
    result = {"type": "tool_result", "tool_use_id": tid,
              "_result": (_digest(sid, "result", t["out_rank"]), failed, t["out_len"] or 0,
                          str(t["error"] or "") if failed else "")}
    return use, result


class _Builder:
    """Collects the entries of one session in Claude Code's transcript shape."""

    def __init__(self, sid):
        self.sid, self.out, self.n_tools = sid, [], 0
        self.pending = None   # a turn with no prompt row (after an idle marker): who started it

    def prompt(self, ms, text, trigger=None):
        e = {"type": "user", "timestamp": _iso(ms), "message": {"role": "user", "content": text or ""}}
        if trigger:
            e["_trigger"] = trigger
        self.out.append(e)
        self.pending = None

    def call(self, ms, mid, model, u, tools, text_chars):
        if self.pending is not None:
            self.prompt(ms, "", self.pending)
        uses, results = [], []
        for t in tools:
            self.n_tools += 1
            use, res = _tool_block(self.sid, t, self.n_tools)
            uses.append(use)
            if res is not None:
                results.append((t["ts"] or ms, res))
        content = uses + ([{"type": "text", "text": "", "_chars": text_chars}] if text_chars else [])
        self.out.append({"type": "assistant", "timestamp": _iso(ms),
                         "message": {"id": mid, "model": model, "usage": u, "content": content}})
        for ts, res in results:
            self.out.append({"type": "user", "timestamp": _iso(ts),
                             "message": {"role": "user", "content": [res]}})


def entries_v2(con, session):
    """(entries, stats) for one 2.x session."""
    sid, stats = session["id"], {}
    fork_from = session["created"] if session.get("fork") else None
    m_where = "session_id = :sid AND json_valid(data)" + (" AND time_created >= :fork" if fork_from else "")
    params = {"sid": sid, "fork": fork_from}
    if fork_from:
        stats["opencode_copied_calls_skipped"] = con.execute(
            "SELECT count(*) FROM session_message WHERE session_id = :sid AND type = 'assistant' "
            "AND time_created < :fork", params).fetchone()[0]
    with_m = f"WITH m AS (SELECT id, seq, data FROM session_message WHERE {m_where} AND type = 'assistant') "
    tools = _tool_rows(con, with_m + _TOOL_COLUMNS.format(fields=_V2_FIELDS.format(err=ERROR_CHARS)), params)
    by_seq = {}
    for (seq, _src, _ord), t in tools.items():
        by_seq.setdefault(seq, []).append(t)
    texts = dict(con.execute(
        with_m + "SELECT seq, sum(n) FROM ("
        "SELECT m.seq AS seq, length(json_extract(j.value, '$.text')) AS n FROM m, json_each(m.data, '$.content') AS j "
        "WHERE j.type = 'object' AND json_extract(j.value, '$.type') = 'text' "
        "UNION ALL SELECT m.seq, length(json_extract(p.data, '$.text')) FROM session_part p JOIN m ON p.message_id = m.id "
        "WHERE p.session_id = :sid AND p.type = 'text' AND json_valid(p.data)) GROUP BY seq", params))
    b = _Builder(sid)
    rows = con.execute(
        "SELECT id, seq, type, time_created, json_extract(data, '$.time.created'), "
        "CASE WHEN type = 'user' THEN json_extract(data, '$.text') END, "
        "json_extract(data, '$.model.id'), json_extract(data, '$.status'), "
        "json_extract(data, '$.tokens.input'), json_extract(data, '$.tokens.output'), "
        "json_extract(data, '$.tokens.reasoning'), json_extract(data, '$.tokens.cache.read'), "
        "json_extract(data, '$.tokens.cache.write'), json_type(data, '$.tokens') "
        f"FROM session_message WHERE {m_where} ORDER BY seq", params)
    model, idle = None, False
    for mid, seq, kind, row_ms, ms, text, mdl, status, i, o, r, cr, cw, has_tokens in rows:
        ms = ms or row_ms
        if kind == "user":
            b.prompt(ms, text)
            idle = False
        elif kind in ("synthetic", "system", "skill") and idle:
            b.pending = ("system", None)   # OpenCode itself started this turn (a notice, a skill, a schedule)
        elif kind == "idle":
            idle = True
        elif kind in ("assistant", "compaction") and has_tokens == "object":
            model = mdl or model
            b.call(ms, mid, model, usage(i, o, r, cr, cw), by_seq.get(seq, []), texts.get(seq) or 0)
            idle = False
    return b.out, stats


def entries_v1(con, session):
    """(entries, stats) for one 1.x session: one call per step-finish part."""
    sid, params = session["id"], {"sid": session["id"]}
    tools = {key[2]: t for key, t in
             _tool_rows(con, _TOOL_COLUMNS.format(fields=_V1_FIELDS.format(err=ERROR_CHARS)), params).items()}
    msgs = con.execute(
        "SELECT id, time_created, json_extract(data, '$.role'), json_extract(data, '$.time.created'), "
        "json_extract(data, '$.modelID'), json_extract(data, '$.tokens.input'), json_extract(data, '$.tokens.output'), "
        "json_extract(data, '$.tokens.reasoning'), json_extract(data, '$.tokens.cache.read'), "
        "json_extract(data, '$.tokens.cache.write') "
        "FROM message WHERE session_id = :sid AND json_valid(data) ORDER BY time_created, id", params).fetchall()
    parts = {}
    for row in con.execute(
            "SELECT p.message_id, p.rowid, p.time_created, json_extract(p.data, '$.type'), "
            "CASE WHEN json_extract(m.data, '$.role') = 'user' AND json_extract(p.data, '$.type') = 'text' "
            "     AND coalesce(json_extract(p.data, '$.ignored'), 0) = 0 THEN json_extract(p.data, '$.text') END, "
            "CASE WHEN json_extract(p.data, '$.type') = 'text' THEN length(json_extract(p.data, '$.text')) END, "
            "json_extract(p.data, '$.tokens.input'), json_extract(p.data, '$.tokens.output'), "
            "json_extract(p.data, '$.tokens.reasoning'), json_extract(p.data, '$.tokens.cache.read'), "
            "json_extract(p.data, '$.tokens.cache.write') "
            "FROM part p JOIN message m ON m.id = p.message_id "
            "WHERE p.session_id = :sid AND json_valid(p.data) AND json_valid(m.data) ORDER BY p.message_id, p.id",
            params):
        parts.setdefault(row[0], []).append(row[1:])
    b = _Builder(sid)
    for mid, row_ms, role, ms, model, i, o, r, cr, cw in msgs:
        ms = ms or row_ms
        own = parts.get(mid, [])
        if role == "user":
            b.prompt(ms, "\n".join(p[3] for p in own if p[3]))
            continue
        if role != "assistant":
            continue
        step, pending, chars, start = 0, [], 0, None
        for rowid, p_ms, kind, _text, n, *tok in own:
            if kind == "step-start":
                start = p_ms
            elif kind == "tool" and rowid in tools:
                pending.append(tools[rowid])
            elif kind == "text":
                chars += n or 0
            elif kind == "step-finish":
                step += 1
                b.call(start or p_ms or ms, f"{mid}:{step}", model, usage(*tok), pending, chars)
                pending, chars, start = [], 0, None
        if not step and any((i, o, cr, cw)):  # a message without steps: its own totals are its one call
            b.call(ms, mid, model, usage(i, o, r, cr, cw), pending, chars)
    return b.out, {}


def entries(path):
    """(entries, stats) for a job path (see job_path). An unreadable session gives no entries and is
    counted in stats["opencode_sessions_unread"]."""
    version, sid, db, mode = split_job(path)
    try:
        with contextlib.closing(connect(db, mode)) as con:
            session = sessions_by_id(con, sid, version)
            if session is None:
                return [], {"opencode_sessions_unread": 1}
            return (entries_v2 if version == 2 else entries_v1)(con, session)
    except sqlite3.Error:
        return [], {"opencode_sessions_unread": 1}


def sessions_by_id(con, sid, version):
    if version == 2:
        cols = _columns(con, "session_v2")
        fork = "fork_session_id" if "fork_session_id" in cols else "NULL"
        row = con.execute(f"SELECT {fork}, time_created FROM session_v2 WHERE id = ?", (sid,)).fetchone()
        return row and {"id": sid, "version": 2, "fork": row[0], "created": row[1] or 0}
    row = con.execute("SELECT time_created FROM session WHERE id = ?", (sid,)).fetchone()
    return row and {"id": sid, "version": 1, "fork": None, "created": row[0] or 0}


# --- jobs and the plain report ----------------------------------------------------------------------

def collect(dbs, snap, since_ms, quality):
    """[(job db, session, all sessions of its database)] for the sessions updated since since_ms, across
    databases; a session in several (a copy, or 1.x and its 2.x migration) counts once, 2.x first."""
    found = {}
    for db in dbs:
        opened = snap.open(db)
        if opened is None:
            quality["opencode_dbs_unsettled" if db in snap.unsettled else "opencode_dbs_unread"] += 1
            continue
        try:
            with contextlib.closing(connect(*opened)) as con:
                all_sessions = sessions(con)
        except sqlite3.Error:
            quality["opencode_dbs_unread"] += 1
            continue
        for sid, s in all_sessions.items():
            prev = found.get(sid)
            if prev is None or (s["version"], s["updated"]) > (prev[1]["version"], prev[1]["updated"]):
                found[sid] = (job_db(opened), s, all_sessions)
    return [v for v in found.values() if v[1]["updated"] >= since_ms]


def plain_jobs(found, since_ms, until_ms, agent_rule):
    """tokensplit.parallel jobs without Isomux: the root session is "main", a sub-agent is its agent's
    name, room = the project's folder name, who causes whom = the session that spawned it."""
    jobs = []
    for db, s, all_sessions in found:
        sub = bool(s["parent"])
        name = name_of(s["agent"], SUBAGENT) if sub else MAIN
        parent = None
        if sub:
            p = all_sessions.get(s["parent"])
            parent = name_of(p["agent"], SUBAGENT) if p and p["parent"] else MAIN
        jobs.append((job_path(db, s), sub, root_of(s["id"], all_sessions), since_ms, until_ms, name,
                     project_name(s), False, agent_rule(name), parent, None))
    return jobs


def build_report(path=None, days=14, now=None, overrides=None, since=None, until=None, label=None, jobs=None):
    """Report dict (the same shape as the Isomux one) for OpenCode databases (experimental)."""
    from . import parallel
    from .attribute import Aggregator, window_bounds
    from .claude_code import classify_plain_prompt
    now, days, since_ms, until_ms = window_bounds(days, now, since, until)
    acc = Aggregator(overrides)
    with Snapshot() as snap:
        found = collect(find_dbs(path or default_dir()), snap, since_ms, acc.quality)
        acc.quality["sessions_total"] += len(found)
        parallel.run(acc, plain_jobs(found, since_ms, until_ms, acc.agent_rule), classifier=classify_plain_prompt,
                     n_jobs=jobs)
    report = acc.result(now, days, since_ms, since, until, label)
    report["source"] = SOURCE
    report.pop("side_costs", None)  # no cost record to compare with
    return report
