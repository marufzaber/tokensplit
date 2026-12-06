# SPDX-License-Identifier: Apache-2.0
"""Rules for who started a turn and what a single tool call is."""
import pytest

from conftest import TS as ts

AGENT = '"Worker A" (agent id: agent-100-aaaa, same manager) from Room "Dev" '


@pytest.mark.parametrize("prompt, expected", [
    ("[Sam] please look", ("member", None)),
    ("[Sam (phone)] please look", ("member", None)),
    (AGENT + "hello", ("agent", "agent-100-aaaa")),
    ("[Scheduled message from your own past self] check CI", ("self_reminder", None)),
    ("--- begin isomux: auto-handoff ---\nbrief", ("handoff", None)),
    ("[automatic handoff] brief", ("handoff", None)),
    ("[Isomux] idle", ("system", None)),
    ("<task-notification>done</task-notification>", ("system", None)),
    ("--- begin isomux: office note ---", ("system", None)),
    ("Your response above was cut off", ("system", None)),
    ("[Request interrupted by user]", ("system", None)),
    ("[Note: something]", ("other", None)),
    ("[Image #1] look", ("other", None)),
    ("plain text", ("other", None)),
])
def test_classify_prompt(prompt, expected):
    assert ts.classify_prompt(prompt) == expected


def test_agent_message_with_checklist_line_is_agent():
    assert ts.classify_prompt(AGENT + "status:\n[x] tests\n[ ] docs") == ("agent", "agent-100-aaaa")


NOTE = "[Note: these messages were queued while you were processing your previous turn.]\n\n"


@pytest.mark.parametrize("prompt, expected", [
    # #24: "[Name] " inside a message body is text, not a member header
    (AGENT + "Sam wrote:\n[Sam] please look", ("agent", "agent-100-aaaa")),
    (AGENT + "status:\n\n[x] tests\n[ ] docs", ("agent", "agent-100-aaaa")),
    (NOTE + AGENT + "status:\n\n[x] tests\n\n[ ] docs", ("agent", "agent-100-aaaa")),
    # queued batches: the note line is skipped; a member message anywhere wins, then an agent
    (NOTE + "[Sam] please look", ("member", None)),
    (NOTE + AGENT + "done\n\n[Sam] hold on", ("member", None)),
    (NOTE + "[Scheduled message from your own past self] wake\n\n" + AGENT + "done", ("agent", "agent-100-aaaa")),
    (NOTE + "[Scheduled message from your own past self] wake", ("self_reminder", None)),
    (NOTE + "[Isomux] idle", ("system", None)),
    ("[Note: something]", ("other", None)),
])
def test_message_headers_only_where_messages_start(prompt, expected):
    assert ts.classify_prompt(prompt) == expected


@pytest.mark.parametrize("prompt, expected", [
    # #37: apps, webhooks and schedules wake an agent with no human in the loop
    ('[App "watchdog"] the runner is down', ("system", None)),
    ('[Webhook "deploy"] CI passed on main', ("system", None)),
    ('[Schedule "nightly"] run the report', ("system", None)),
    ('[Schedule "Nightly build (GitHub webhook nightly-build)"] go', ("system", None)),
    (NOTE + '[Webhook "deploy"] CI passed', ("system", None)),
    (NOTE + AGENT + "done\n\n" + '[App "watchdog"] down', ("agent", "agent-100-aaaa")),
    (NOTE + '[App "watchdog"] down\n\n[Sam] hold on', ("member", None)),
    # a member writing from an app is still a member, however long the app label
    ('[Nil (App hello, page "/recipes/3", title "Pasta")] add salt', ("member", None)),
    ('[Nil (App hello, page "/recipes/3", title "A very long recipe title that goes on and on")] add salt',
     ("member", None)),
    (NOTE + AGENT + "done\n\n" + '[Nil (App hello, page "/x", title "T")] ok', ("member", None)),
])
def test_app_webhook_schedule_are_system(prompt, expected):
    assert ts.classify_prompt(prompt) == expected


def bash(cmd):
    return {"name": "Bash", "input": {"command": cmd}}


C = 'curl -s localhost:4000{} -H "Authorization: Bearer $T"'


@pytest.mark.parametrize("block, expected", [
    # plain project work
    (bash("git status"), "work"),
    (bash("ls -la"), "work"),
    ({"name": "Edit", "input": {}}, "work"),
    ({"name": "WebFetch", "input": {}}, "work"),
    ({"name": "mcp__github__create_pr", "input": {}}, "work"),
    # coordination: office API routes and coordination tools
    (bash(C.format("/api/agents/a-1/messages") + " -X POST -d @m.json"), "coordination"),
    (bash(C.format("/api/tasks")), "coordination"),
    (bash(C.format("/agents?back=1")), "coordination"),
    (bash(C.format("/api/agent-reference/tasks")), "coordination"),
    (bash(C.format("/api/memory")), "coordination"),
    (bash(C.format("/api/pager")), "coordination"),
    (bash(C.format("/api/members-chat")), "coordination"),
    (bash(C.format("/api/asks")), "coordination"),
    (bash(C.format("/api/users")), "coordination"),
    (bash(C.format("/api/api-token-inboxes/p-1/messages")), "coordination"),
    (bash(C.format("/api/rooms")), "coordination"),
    (bash(C.format("/api/tasks") + " | python3 -c 'import sys'"), "coordination"),
    (bash(C.format("/api/tasks") + " | python3 -I -c 'import sys'"), "coordination"),
    (bash(C.format("/api/tasks") + " | jq ."), "coordination"),
    ({"name": "SendMessage", "input": {}}, "coordination"),
    ({"name": "Agent", "input": {}}, "coordination"),
    ({"name": "Task", "input": {}}, "coordination"),
    ({"name": "ScheduleWakeup", "input": {}}, "coordination"),
    ({"name": "CronCreate", "input": {}}, "coordination"),
    # office API routes that are product work
    (bash(C.format("/api/apps")), "work"),
    (bash(C.format("/api/cronjobs")), "work"),
    (bash(C.format("/api/skills")), "work"),
    # mixed: office API plus real work in one command -> split half/half later
    (bash(C.format("/api/tasks/7") + " -X PATCH && git push"), "mixed"),
    (bash(C.format("/api/tasks/7") + " ; python3 build.py"), "mixed"),
    (bash(C.format("/api/tasks/7") + " && pytest -q"), "mixed"),
    # member-facing routes are work
    (bash(C.format("/api/agents/a-1/preview-url") + " -X POST"), "work"),
    (bash(C.format("/api/agents/a-1/read-file") + " -X POST"), "work"),
    (bash(C.format("/api/agents/a-1/edit-file") + " -X POST"), "work"),
    (bash(C.format("/api/agents/a-1/browser") + " -X POST"), "work"),
    (bash(C.format("/api/agents/a-1/secret-requests") + " -X POST"), "work"),
    # monitoring: own usage and context
    (bash(C.format("/api/agents/a-1/subscription")), "monitoring"),
    (bash(C.format("/api/agents/a-1/context")), "monitoring"),
    (bash(C.format("/api/usage")), "monitoring"),
    # neutral: decided by the rest of the turn
    ({"name": "ToolSearch", "input": {}}, "neutral"),
    ({"name": "Skill", "input": {}}, "neutral"),
    ({"name": "SomeFutureTool", "input": {}}, "neutral"),
    ({"input": {}}, "neutral"),
])
def test_classify_tool(block, expected):
    assert ts.classify_tool(block) == expected


@pytest.mark.parametrize("route", ["diff", "terminal-command"])
def test_member_facing_diff_and_terminal_are_work(route):
    assert ts.classify_tool(bash(C.format(f"/api/agents/a-1/{route}") + " -X POST")) == "work"


def test_text_of():
    assert ts.text_of("abc") == "abc"
    assert ts.text_of(None) == ""
    blocks = [{"type": "text", "text": "a"},
              {"type": "tool_result", "content": "b"},
              {"type": "tool_result", "content": [{"type": "text", "text": "c"}]},
              {"type": "tool_use", "input": {"k": 1}},
              {"type": "image"}]
    assert ts.text_of(blocks) == 'a\nb\n[{"type": "text", "text": "c"}]\n{"k": 1}'
