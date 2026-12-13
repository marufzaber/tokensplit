# SPDX-License-Identifier: Apache-2.0
"""Source: plain Claude Code (no Isomux). Reads <claude-dir>/projects and splits spend per
project (room), main session and sub-agent type (agent), with who-causes-whom from the main
session (or a parent sub-agent) to each sub-agent it spawned. Read-only.

Layout read:
  <claude-dir>/projects/<project>/<session>.jsonl                          main session
  <claude-dir>/projects/<project>/<session>/subagents/agent-<id>.jsonl     a sub-agent
  <claude-dir>/projects/<project>/<session>/subagents/agent-<id>.meta.json  {agentType, toolUseId, spawnDepth, ...}

Agent teams (in-process teammates) are stored like sub-agents, with "teamName" and "name" in
meta.json. A teammate's turns start with <teammate-message teammate_id="sender">; the lead (main
session) receives "Another Claude session sent a message:" followed by the same tag. So for teams,
who causes whom is per turn (the sender of the message that started it), not the teammate's whole
spend; the lead is called "team-lead" in messages and "main" in the report.

Names in the report: "main", the sub-agent's agentType / teammate name (built-in such as Explore,
a custom agent name, or the name the lead gave a teammate), and the project's directory name.
Never the free-text description, a message, or a summary.
"""
import glob, json, os, re

from . import parallel
from .attribute import Aggregator, window_bounds
from .sources import session_id, transcript_files

MAIN = "main"
LEAD = "team-lead"  # the lead's name in teammate messages
_TEAMMATE_MSG = re.compile(r'<teammate-message\s+teammate_id="([^"]*)"')
_PEER_INTRO = "Another Claude session sent a message:"
SUBAGENT = "sub-agent"  # agentType missing or not name-like
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.:+-]{0,39}$")

# User-role prompts that Claude Code writes itself: not a human starting a turn.
_SYSTEM_PREFIXES = (
    "<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>", "Caveat: ",
    "<bash-stdout>", "<bash-stderr>",
    "<task-notification>", "[Request interrupted", "This session is being continued from a previous conversation",
    "<system-reminder>", "Your response above was cut off", "<user-prompt-submit-hook>",
)


def default_dir():
    """Where Claude Code writes: $CLAUDE_CONFIG_DIR when set, else ~/.claude."""
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def classify_plain_prompt(text):
    """(trigger, sender) for a turn-starting prompt in a plain Claude Code session: the human,
    unless Claude Code injected it. A slash command (<command-name>) or !-command is the human."""
    t = text.lstrip()
    if t.startswith(_PEER_INTRO):
        t = t[len(_PEER_INTRO):].lstrip()
        m = _TEAMMATE_MSG.match(t)
        return "agent", (_sender(m.group(1)) if m else "other session")
    m = _TEAMMATE_MSG.match(t)
    if m:
        return "agent", _sender(m.group(1))
    if t.startswith(_SYSTEM_PREFIXES):
        return "system", None
    return "member", None


def _sender(teammate_id):
    return MAIN if teammate_id == LEAD else _name(teammate_id, SUBAGENT)


def _name(value, fallback):
    value = str(value or "").strip()
    return value if _NAME.match(value) else fallback


def _meta(path):
    try:
        with open(path[:-len(".jsonl")] + ".meta.json") as fh:
            m = json.load(fh)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def _project_name(path, is_sub):
    """The project's directory name: basename of the session's cwd, else the projects folder name."""
    main = path if not is_sub else os.path.dirname(os.path.dirname(path)) + ".jsonl"
    for candidate in (main, path):
        try:
            with open(candidate) as fh:
                for i, line in enumerate(fh):
                    if i > 50:
                        break
                    try:
                        cwd = json.loads(line).get("cwd")
                    except ValueError:
                        continue
                    if cwd:
                        return _name(os.path.basename(cwd.rstrip("/")), "?")
        except OSError:
            continue
    folder = os.path.basename(os.path.dirname(main))
    return _name(folder.strip("-").rsplit("-", 1)[-1], "?")


def _parent(path, meta):
    """Name of the agent that spawned this sub-agent: main, or the sub-agent whose transcript
    holds the spawning tool call (nested sub-agents)."""
    tid = meta.get("toolUseId")
    if not tid or (meta.get("spawnDepth") or 1) <= 1:
        return MAIN
    for sib in glob.glob(os.path.join(os.path.dirname(path), "*.jsonl")):
        if sib == path:
            continue
        try:
            with open(sib) as fh:
                if f'"id":"{tid}"' in fh.read().replace(" ", ""):
                    return _name(_meta(sib).get("agentType"), SUBAGENT)
        except OSError:
            continue
    return MAIN


SOURCE = "claude_code"


def file_job(f, is_sub, since_ms, until_ms, agent_rule):
    """The tokensplit.parallel job for one Claude Code transcript (classify with classify_plain_prompt)."""
    room = _project_name(f, is_sub)
    meta = _meta(f) if is_sub else {}
    teammate = bool(meta.get("teamName"))
    if teammate:
        name, spawner = _name(meta.get("name") or meta.get("agentType"), SUBAGENT), None
    elif is_sub:
        name, spawner = _name(meta.get("agentType"), SUBAGENT), _parent(f, meta)
    else:
        name, spawner = MAIN, None
    # A teammate's first prompt is a message from the lead: classify it, don't force "subagent".
    return (f, is_sub, session_id(f, is_sub), since_ms, until_ms, name, room, False, agent_rule(name), spawner,
            not teammate)


def build_report(claude_dir=None, days=14, now=None, overrides=None, since=None, until=None, label=None,
                 jobs=None):
    """Report dict (same shape as the Isomux one) for a plain Claude Code directory."""
    claude_dir = claude_dir or default_dir()
    now, days, since_ms, until_ms = window_bounds(days, now, since, until)
    acc = Aggregator(overrides)
    work = []  # one job per transcript file (tokensplit.parallel)
    for f, is_sub in transcript_files([os.path.join(claude_dir, "projects")]):
        if os.path.getmtime(f) * 1000 < since_ms:
            continue
        acc.quality["sessions_total"] += 1
        work.append(file_job(f, is_sub, since_ms, until_ms, acc.agent_rule))
    parallel.run(acc, work, classifier=classify_plain_prompt, n_jobs=jobs)
    report = acc.result(now, days, since_ms, since, until, label)
    report["source"] = SOURCE  # an Isomux report has no "source"; the HTML words it per source (#68)
    return report
