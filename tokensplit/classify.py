# SPDX-License-Identifier: Apache-2.0
"""Turn triggers (who started a turn) and tool-call labels (work / coordination / ...)."""
import re

WORK_TOOLS = {"Edit", "Write", "Read", "Grep", "Glob", "NotebookEdit", "WebSearch", "WebFetch",
              "TaskStop", "Monitor", "TodoWrite", "ReportFindings", "bash"}
COORD_TOOLS = {"SendMessage", "Agent", "Task", "ScheduleWakeup", "CronCreate"}
NEUTRAL_TOOLS = {"ToolSearch", "Skill", "ExitPlanMode", "EnterPlanMode"}

# Office API paths that are coordination (talking to/about the office), vs product work.
COORD_API = re.compile(
    r"localhost:4000/(?:api/agents|agents|api/tasks|api/agent-reference|api/memory|api/pager|"
    r"api/members-chat|api/asks|api/users|api/api-token-inboxes|api/rooms)")
WORK_API = re.compile(r"localhost:4000/api/(?:apps|cronjobs|webhooks|skills|storage)")
# Showing results to a member (files, previews, browser) is part of the work.
MEMBER_API = re.compile(r"localhost:4000/api/agents/[^/\s\"]+/(?:browser|read-file|edit-file|preview-url|secret-requests|diff|terminal-command)")
# Checking one's own usage limits or context fullness.
MONITOR_API = re.compile(r"localhost:4000/api/(?:agents/[^/\s\"]+/(?:subscription|context)|usage)")
# Real project work inside a shell command (after curl calls are removed).
WORK_SIGNAL = re.compile(r"\b(?:git|gh|npm|npx|pnpm|bun|node|pytest|make|cargo|docker|rsync|ssh|sqlite3|psql|"
                         r"sed -i|uv|pip)\b|\bpython3? (?!-I -)(?!-c)")
COORD_STRIP = re.compile(r"curl[^\n;|&]*localhost:4000[^\n;|&]*")
# A heredoc body (message text, a script on stdin) up to its end marker, or to the end of the command.
# Its words are data, not commands: "please run pytest" in a message is not work (#31). The command
# that reads the heredoc (python3 -, git commit -F -) stays and still counts.
# Not a here-string (<<<) or a shift (x << 3): the delimiter starts with a letter or underscore.
HEREDOC_BODY = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1[^\n]*\n.*?(?:^[ \t]*\2[ \t]*$|\Z)",
                          re.S | re.M)
# A heredoc fed to one of these is a script that runs: its body is commands, so it is kept.
INTERPRETERS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "python", "python3", "node", "deno", "bun", "ruby",
                "perl", "php", "ssh", "sudo", "env", "xargs", "uv", "sqlite3", "psql", "mysql"}
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;&|(]|\$\(")


def _feeds_interpreter(cmd, start):
    """Does the heredoc operator at `start` feed a command that runs its input as code?"""
    line = cmd[cmd.rfind("\n", 0, start) + 1:start]
    segment = _SEGMENT_SPLIT.split(line)[-1].split()
    words = [w for w in segment if "=" not in w.split("/")[0]]   # skip VAR=x assignments
    return bool(words) and words[0].rsplit("/", 1)[-1] in INTERPRETERS


def _strip_heredocs(cmd):
    return HEREDOC_BODY.sub(lambda m: m.group(0) if _feeds_interpreter(cmd, m.start()) else " ", cmd)
# Pretty-printing an office API reply is part of the API call, not project work (#30).
API_FORMAT = re.compile(r"\|\s*python3? -m json\.tool\b")
POLL = re.compile(r"\bsleep\b|until .*; do|while .*; do")

# Message headers. They are matched only where a message starts (see classify_prompt), never
# inside a message body, where "[x] tests" or a quoted "[Sam] said" is just text (#24).
AGENT_MSG = re.compile(r'"([^"]+)" \(agent id: (agent-[0-9a-z-]+)')
# Messages that Isomux delivers from an app, a webhook or a schedule: no human is in the loop (#37).
EXTERNAL = ('[App "', '[Webhook "', '[Schedule "')
_NOT_MEMBER = r'(?!Note:|Isomux|Request interrupted|Scheduled message|automatic handoff|Image|App "|Webhook "|Schedule ")'
# A member's label: a short name (with an optional device, "[Sam (phone)] "), or a name followed by
# the app it wrote from, which can be long: [Nil (App hello, page "/recipes/3", title "Pasta")]
_MEMBER_NAME = r'(?:[^\]\n]{{{min},40}}|[^\]\n(]{{1,40}} \(App [^\n]{{1,300}}?\))'
MEMBER_MSG = re.compile(r"\[" + _NOT_MEMBER + "(" + _MEMBER_NAME.format(min=1) + r")\] ")
# Isomux puts one note line before messages that were queued during a turn; the queued messages
# follow, each starting after a blank line. At those boundaries a member name needs 2+ characters,
# so checklist lines ("[x] ", "[ ] ") after a blank line in an agent's message never match.
LEADING_NOTE = re.compile(r"\[Note: [^\n]*\]\n+")
QUEUED_MEMBER = re.compile(r"\n\n\[" + _NOT_MEMBER + "(" + _MEMBER_NAME.format(min=2) + r")\] ")
QUEUED_AGENT = re.compile(r'\n\n"([^"]+)" \(agent id: (agent-[0-9a-z-]+)')


def classify_prompt(t):
    """Return (trigger, sender_agent_id) for a new-turn prompt.

    Member and agent headers count only where a message starts: at the start of the prompt, or in
    a queued batch (a leading note line) at the start of each queued message. Inside a message
    body, "[x] tests" or a quoted "[Sam] said" is just text (#24). In a queued batch a member
    message wins over an agent message, and either wins over reminders and notices.
    Known limit: inside a queued agent message, a blank line followed by "[ok] " (2+ characters)
    still reads as a member header, since the transcript does not mark message boundaries."""
    note = LEADING_NOTE.match(t)
    first = t[note.end():] if note else t
    if note:
        if MEMBER_MSG.match(first) or QUEUED_MEMBER.search(first):
            return "member", None
        m = AGENT_MSG.match(first) or QUEUED_AGENT.search(first)
        if m:
            return "agent", m.group(2)
    if first.startswith("[Scheduled message from your own past self"):
        return "self_reminder", None
    if "--- begin isomux: auto-handoff" in t or first.startswith("[automatic handoff"):
        return "handoff", None
    if (first.startswith("[Isomux") or first.startswith("<task-notification>") or "--- begin isomux:" in t
            or first.startswith("Your response above was cut off") or first.startswith("[Request interrupted")
            or first.startswith(EXTERNAL)):
        return "system", None
    if MEMBER_MSG.match(first):
        return "member", None
    m = AGENT_MSG.match(first)
    if m:
        return "agent", m.group(2)
    return "other", None


def does_work(cmd):
    """Does a shell command do project work outside its office API calls?"""
    rest = _strip_heredocs(cmd)
    rest = API_FORMAT.sub(" ", COORD_STRIP.sub(" ", rest))
    return bool(WORK_SIGNAL.search(rest))


def _bash_label(cmd):
    no_member = MEMBER_API.sub(" ", cmd)
    no_monitor = MONITOR_API.sub(" ", no_member)
    if COORD_API.search(no_monitor):
        # a command that also does real project work is split half/half
        return "mixed" if does_work(cmd) else "coordination"
    if MONITOR_API.search(no_member):
        # checking usage or context inside a command that does project work is part of that work (#30)
        return "work" if does_work(cmd) else "monitoring"
    return "work"


def classify_tool(b, ov=None):
    """Label one tool_use block. `ov` (tokensplit.overrides.Overrides) applies user rules first."""
    name = b.get("name", "")
    if ov is not None:
        rule = ov.tool_rule(name)
        if rule:
            return rule[1]
    if name.startswith("mcp__"):
        return "work"
    if name in ("Bash",):
        cmd = (b.get("input") or {}).get("command", "")
        if ov is None or not ov.routes:
            return _bash_label(cmd)
        rest, forced, _ = ov.strip_routes(cmd)
        base = _bash_label(rest)
        if not forced:
            return base
        if "coordination" in forced or base in ("coordination", "mixed"):
            work_too = base == "mixed" or "work" in forced or does_work(rest)
            return "mixed" if work_too else "coordination"
        if "monitoring" in forced or base == "monitoring":
            return "monitoring"
        return "work"
    if name in COORD_TOOLS:
        return "coordination"
    if name in WORK_TOOLS:
        return "work"
    return "neutral"
