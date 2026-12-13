# SPDX-License-Identifier: Apache-2.0
"""Waste and stall rules: tool calls that repeat earlier ones without anything having changed.

All rules are deterministic and work per session, in call order. A call is labeled waste (or
stall) only when every tool call in it is a repeat; one new tool call makes the whole call work.

A repeat only counts while nothing has changed since the earlier call. Two kinds of change:

- the agent changed state: Edit, Write, NotebookEdit, or a shell command that is not read-only
  (#25: re-running tests after fixing the code is work, not waste);
- the context was reset (compaction, handoff, /clear): the agent no longer has what it read, so
  reading it again is work. Seen as a call whose input is less than half the previous call's.

Rules, for a tool call in a work-labeled call:

  identical      same tool and input as an earlier call, and the earlier one failed or returned
                 exactly the same result. Polling (sleep/until/while loops, Monitor) is stall.
                 For WebFetch and WebSearch only context resets count as a change.
  retry_error    the same tool as the previous failed call, with a nearly identical input, failing
                 again with a nearly identical error (>= 90% similar). For shell commands only flags,
                 spacing and quoting may differ; other tools: >= 90% similar input.
  reread         Read (or a plain `cat FILE`) of a file already read in full, with no change since,
                 with a different input (an identical one is for `identical`). Logs and task
                 output files are skipped: something else may be writing them.

Retrying after a transient error (usage or rate limit, overload, timeout, network) is never waste.
  refetch        WebFetch of the same URL and offset, with another question, already fetched
                 successfully since the last context reset.
  research       WebSearch for a query already searched (ignoring case, spacing and punctuation)
                 since the last context reset.
"""
import functools, json, re
from difflib import SequenceMatcher

from .carry import is_reset
from .classify import POLL

MUTATING_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit", "apply_patch", "patch"}  # Codex, OpenCode patches
SIMILAR = 0.9
MAX_SIMILAR_CHARS = 4000  # longer inputs are not compared for near-duplicates (cost)

# Shell commands that only read. Anything else may change state.
READ_ONLY_CMDS = {"cat", "ls", "head", "tail", "grep", "rg", "egrep", "fgrep", "find", "wc", "pwd", "echo",
                  "printf", "which", "file", "stat", "du", "df", "tree", "jq", "sort", "uniq", "cut", "sleep",
                  "date", "cd", "true", "test", "[", "diff", "less", "nl", "column", "realpath", "basename",
                  "dirname", "env", "whoami", "id", "hostname", "uname", "ps", "read", "exit", "break",
                  "continue", "export", "local", "set", "[[", "xargs"}
SHELL_WORDS = {"while", "until", "if", "then", "else", "elif", "do", "done", "fi", "{", "}", "!", "time"}
GH_API_WRITES = {"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"}
READ_ONLY_GIT = {"status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "remote", "describe",
                 "shortlog", "grep", "branch"}
READ_ONLY_GH = {("pr", "view"), ("pr", "list"), ("pr", "checks"), ("pr", "diff"), ("pr", "status"),
                ("issue", "view"), ("issue", "list"), ("run", "view"), ("run", "list"), ("repo", "view")}
SEGMENT = re.compile(r"&&|\|\||[;|\n]")
CAT_FILE = re.compile(r"^\s*cat\s+(['\"]?)([^\s'\";|&<>]+)\1\s*$")


def _segment_read_only(seg):
    words = [x for x in seg.split() if not re.match(r"^\d*[<>]", x)]  # 2>&1, </dev/null
    while words and (words[0] in SHELL_WORDS or ("=" in words[0] and not words[0].startswith("="))):
        words = words[1:]  # loop/if keywords and VAR=value prefixes
    if not words or words[0] in ("for", "case"):
        return True
    w = words[0].rsplit("/", 1)[-1]
    if w == "xargs":  # judge the command xargs runs
        rest = [x for x in words[1:] if not x.startswith("-")]
        return _segment_read_only(" ".join(rest)) if rest else True
    if w in READ_ONLY_CMDS:
        return not (w == "find" and ("-delete" in words or "-exec" in words))
    if w == "sed":
        return not any(x.startswith("-i") for x in words[1:])
    if w == "git":
        sub = next((x for x in words[1:] if not x.startswith("-")), "")
        return sub in READ_ONLY_GIT and not (sub == "branch" and any(x in ("-d", "-D", "-m", "-M") for x in words))
    if w == "gh":
        args = [x for x in words[1:] if not x.startswith("-")]
        if args[:1] == ["api"]:
            return not any(x.split("=", 1)[0] in GH_API_WRITES for x in words[2:])
        return tuple(args[:2]) in READ_ONLY_GH
    return False


QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
WEB_TOOLS = {"WebFetch", "WebSearch"}
TRANSIENT = re.compile(r"usage limit|hit your .{0,20}limit|rate.?limit|overloaded|timed? ?out|timeout|"
                       r"temporarily|try again|retry-after|ECONNRESET|ETIMEDOUT|connection (?:reset|refused)|"
                       r"proxy refused|\bHTTP (?:429|5\d\d)\b|\b(?:429|502|503|504|522|529)\b", re.I)
GROWING = re.compile(r"\.(?:log|out|output)$|/tasks/")


def input_json(b):
    """A tool call's input as canonical JSON (sorted keys), computed once per call block."""
    s = b.get("_json")
    if s is None:
        s = b["_json"] = json.dumps(b.get("input"), sort_keys=True)
    return s


@functools.lru_cache(maxsize=8192)  # agents run the same commands again and again
def read_only_command(cmd):
    """True when every part of a shell command only reads (no redirect into a file).
    Quoted strings (jq filters, messages) are blanked first so their | ; > do not count."""
    cmd = QUOTED.sub("''", cmd)
    cmd = re.sub(r"\$\(|[()`]", ";", cmd)  # command substitutions and subshells are commands too
    if re.search(r"(?<![0-9&])>(?!&)|>>|\btee\b", re.sub(r"[0-9]?>\s*/dev/null|2>&1", " ", cmd)):
        return False
    return all(_segment_read_only(s) for s in SEGMENT.split(cmd))


def changes_state(b):
    name = b.get("name", "")
    if name in MUTATING_TOOLS:
        return True
    if name == "Bash":
        return not read_only_command((b.get("input") or {}).get("command", "") or "")
    return False


def _search_key(inp):
    """A search's query ignoring case, spacing and punctuation, plus its other options (domains)."""
    q = " ".join(re.sub(r"[^\w\s]", " ", (inp.get("query") or "").lower()).split())
    rest = {k: v for k, v in inp.items() if k != "query"}
    return q + "\x00" + json.dumps(rest, sort_keys=True) if q else None


def _read_key(b):
    """(path, full) for a Read or a plain `cat FILE`, else None."""
    inp = b.get("input") or {}
    if b.get("name") == "Read" and inp.get("file_path"):
        full = not inp.get("offset") and not inp.get("limit") and not inp.get("pages")
        return inp["file_path"], full
    if b.get("name") == "Bash":
        m = CAT_FILE.match(inp.get("command", "") or "")
        if m:
            return m.group(2), True
    return None


def _fetch_key(inp):
    """The page part a WebFetch reads: everything but the question asked about it (url, offset)."""
    return json.dumps({k: v for k, v in inp.items() if k != "prompt"}, sort_keys=True)


def _transient(r, name=""):
    """A failure worth retrying as is: a limit, overload, timeout or network error. Web tools report
    some of these (HTTP 5xx) as a normal result, so for them the text decides, not the error flag."""
    if not r or not (r[1] or name in WEB_TOOLS):
        return False
    return bool(TRANSIENT.search((r[3] if len(r) > 3 else "")[:300]))


def _words(cmd):
    """A command's words with quotes removed: (non-flag words in order, set of flags)."""
    ws = re.sub(r"['\"]", " ", cmd or "").split()
    return [w for w in ws if not w.startswith("-")], {w for w in ws if w.startswith("-")}


def _near_retry(name, prev_inp, inp, prev_json, cur_json):
    """Nearly the same call. A shell command may differ only in flags, spacing and quoting: a
    different file, test id or other argument is a new attempt, not a retry. Other tools: >= 90%
    similar inputs."""
    if name == "Bash":
        a, b = _words(prev_inp.get("command")), _words(inp.get("command"))
        return a[0] == b[0] and a != b
    return _similar(prev_json, cur_json)


def _similar_text(a, b):
    return a == b or _similar(a, b)


def _similar(a, b):
    if a == b or len(a) > MAX_SIMILAR_CHARS or len(b) > MAX_SIMILAR_CHARS:
        return False
    sm = SequenceMatcher(None, a, b, autojunk=False)
    return sm.real_quick_ratio() >= SIMILAR and sm.quick_ratio() >= SIMILAR and sm.ratio() >= SIMILAR


class WasteTracker:
    """Feed calls in order with `label(call, label, results)`; returns the possibly changed label."""

    def __init__(self):
        self.change = 0         # bumps on any state change or context reset
        self.reset = 0          # bumps on context resets only
        self.prev_input = None
        self.sigs = {}          # signature -> (result hash, failed, epoch, transient error)
        self.failed = {}        # tool name -> (input json, change epoch, error text, input) of the latest failure
        self.reads = {}         # path -> (change epoch, signature) of the latest full, successful read
        self.urls = {}          # url -> reset epoch
        self.queries = {}       # normalized query -> reset epoch
        self.hits = {}          # rule -> count of tool calls it matched

    def _context(self, c):
        inp = c.get("input_all", 0)
        if not inp:  # synthetic entries (no real model call) say nothing about the context
            return
        if is_reset(self.prev_input, inp):  # the same rule carry uses (carry.py)
            self.change += 1
            self.reset += 1
        self.prev_input = inp

    def _epoch(self, name):
        """Workspace changes do not change a web page or search results; context resets still count."""
        return self.reset if name in WEB_TOOLS else self.change

    def _verdict(self, b, r):
        """(rule, kind) for one tool call: kind is 'waste' or 'stall', or (None, None)."""
        name = b.get("name", "")
        inp = b.get("input") or {}
        s = input_json(b)
        prev = self.sigs.get(name + s)
        if prev and r and prev[2] == self._epoch(name) and not prev[3] and (prev[1] or prev[0] == r[0]):
            poll = name == "Monitor" or POLL.search(s)
            return "identical", "stall" if poll else "waste"
        if r and r[1] and not _transient(r, name):
            f = self.failed.get(name)
            if (f and f[1] == self.change and _near_retry(name, f[3], inp, f[0], s)
                    and _similar_text(f[2], r[3] if len(r) > 3 else "")):
                return "retry_error", "waste"
        if r and not r[1]:
            rk = _read_key(b)
            seen = self.reads.get(rk[0]) if rk and not GROWING.search(rk[0]) else None
            # an identical read is the `identical` rule's to judge (the file may have changed outside)
            if seen and seen[0] == self.change and seen[1] != name + s:
                return "reread", "waste"
            if name == "WebFetch" and inp.get("url") and self.urls.get(_fetch_key(inp)) == self.reset:
                return "refetch", "waste"
            if name == "WebSearch":
                q = _search_key(inp)
                if q and self.queries.get(q) == self.reset:
                    return "research", "waste"
        return None, None

    def _remember(self, b, r, lab):
        name = b.get("name", "")
        inp = b.get("input") or {}
        s = input_json(b)
        prev = self.sigs.get(name + s)
        repeat = prev is not None and prev[2] == self.change  # re-running the same command changes nothing new
        if not repeat and changes_state(b) and (name != "Bash" or lab in ("work", "mixed")):
            self.change += 1
        if r:
            self.sigs[name + s] = (r[0], r[1], self._epoch(name), _transient(r, name))
            if r[1]:
                self.failed[name] = (s, self.change, r[3] if len(r) > 3 else "", inp)
            else:
                self.failed.pop(name, None)
                rk = _read_key(b)
                if rk and rk[1]:
                    self.reads[rk[0]] = (self.change, name + s)
                if name == "WebFetch" and inp.get("url") and not _transient(r, name):
                    self.urls[_fetch_key(inp)] = self.reset
                if name == "WebSearch" and _search_key(inp):
                    self.queries[_search_key(inp)] = self.reset
        if name in MUTATING_TOOLS:
            self.reads.pop(inp.get("file_path") or inp.get("notebook_path"), None)

    def label(self, c, lab, results):
        self._context(c)
        if lab != "work" or not c["tools"]:
            for b in c["tools"]:
                self._remember(b, results.get(b.get("id")), lab)
            return lab
        verdicts = []
        for b in c["tools"]:
            r = results.get(b.get("id"))
            verdicts.append(self._verdict(b, r))
        for b in c["tools"]:
            self._remember(b, results.get(b.get("id")), lab)
        if verdicts and all(k for _, k in verdicts):
            c["waste_rules"] = sorted({rule for rule, _ in verdicts})
            stall = [b for b, (_, k) in zip(c["tools"], verdicts) if k == "stall"]
            if stall:
                c["stall_tool"] = stall[0]
            for rule, _ in verdicts:
                self.hits[rule] = self.hits.get(rule, 0) + 1
            return "stall" if any(k == "stall" for _, k in verdicts) else "waste"
        return lab
