# SPDX-License-Identifier: Apache-2.0
"""Turn triggers (who started a turn) and tool-call labels (work / coordination / ...)."""
import re

WORK_TOOLS = {"Edit", "Write", "Read", "Grep", "Glob", "NotebookEdit", "WebSearch", "WebFetch",
              "TaskStop", "Monitor", "TodoWrite", "ReportFindings", "bash"}
COORD_TOOLS = {"SendMessage", "Agent", "Task", "ScheduleWakeup", "CronCreate"}
NEUTRAL_TOOLS = {"ToolSearch", "Skill", "ExitPlanMode", "EnterPlanMode"}
# Codex CLI tools (tokensplit.codex; its shell tools are read as Bash): hand-offs to its own agents
# are coordination, as Agent and SendMessage are; the rest is work. tool_search is neutral.
WORK_TOOLS |= {"apply_patch", "view_image", "update_plan", "write_stdin", "imagegen"}
COORD_TOOLS |= {"spawn_agent", "send_message", "send_input", "followup_task", "wait_agent", "list_agents",
                "close_agent", "resume_agent", "interrupt_agent", "stop_agent"}
# OpenCode tools (tokensplit.opencode maps shell, read, edit, write, glob, grep, webfetch, websearch,
# todowrite, skill and subagent onto the Claude tools above): the rest of its built-in work tools.
WORK_TOOLS |= {"patch", "list", "todoread", "codesearch", "lsp"}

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
                "perl", "php", "ssh", "env", "xargs", "uv", "sqlite3", "psql", "mysql"}
_VERSIONED = re.compile(r"^(python|python3|ruby|perl|node|php)[\d.]*$")   # python3.12 -> python3 (#42)
# Wrappers that run the next command; skipped (with their options and numeric arguments) before the
# first word (#42). sudo is a wrapper, not an interpreter: `sudo tee f <<EOF` writes text.
WRAPPERS = {"timeout", "time", "nohup", "nice", "exec", "stdbuf", "ionice", "sudo", "command"}
_WRAPPER_ARG = re.compile(r"^(?:-.*|\d+(?:\.\d+)?[smhd]?)$")
_TAKES_VALUE = {"-u", "-g", "-n", "-s", "-k", "--signal", "--kill-after", "--user", "--group"}
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;&|(]|\$\(")
_PIPE_TO = re.compile(r"\|\s*(\S+)")


def _is_interpreter(word):
    word = word.rsplit("/", 1)[-1]
    m = _VERSIONED.match(word)
    return (m.group(1) if m else word) in INTERPRETERS


def _first_command_word(segment):
    words = [w for w in segment.split() if "=" not in w.split("/")[0]]   # skip VAR=x assignments
    i = 0
    while i < len(words) and words[i].rsplit("/", 1)[-1] in WRAPPERS:
        i += 1
        while i < len(words) and _WRAPPER_ARG.match(words[i]):
            i += 2 if words[i] in _TAKES_VALUE else 1
    return words[i] if i < len(words) else ""


def _feeds_interpreter(cmd, start):
    """Does the heredoc operator at `start` feed a command that runs its input as code? Either the
    command it belongs to is an interpreter, or the opener line pipes on into one (`cat <<EOF | bash`)."""
    line_start = cmd.rfind("\n", 0, start) + 1
    line_end = cmd.find("\n", start)
    before = cmd[line_start:start]
    after = cmd[start:line_end if line_end != -1 else len(cmd)]
    if _is_interpreter(_first_command_word(_SEGMENT_SPLIT.split(before)[-1])):
        return True
    return any(_is_interpreter(_first_command_word(m.group(1))) for m in _PIPE_TO.finditer(after))


def _strip_heredocs(cmd):
    """Remove heredoc bodies that are text; keep scripts fed to an interpreter, but strip text heredocs
    nested inside them (#42)."""
    def repl(m):
        if not _feeds_interpreter(cmd, m.start()):
            return " "
        whole = m.group(0)
        nl = whole.find("\n")
        return whole[:nl + 1] + _strip_heredocs(whole[nl + 1:])
    return HEREDOC_BODY.sub(repl, cmd)


# The text printed by echo/printf is data, not commands (#42): `echo "git is clean"`.
# A double-quoted arg with command substitution runs commands, so it is kept:
# `echo "sha $(git rev-parse HEAD)"`.
ECHO_TEXT = re.compile(r"\b(?:echo|printf)\b(?:\s+-\w+)*(?:\s+(?:'[^'\n]*'|\"(?:[^\"\\\n$`]|\\.|\$(?!\())*\"))+")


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
    rest = ECHO_TEXT.sub(" ", _strip_heredocs(cmd))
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
