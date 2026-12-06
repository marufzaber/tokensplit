# SPDX-License-Identifier: Apache-2.0
"""Every labeling rule, checked on a synthetic session (tests/fixtures/make_fixtures.py)."""
import pytest

from conftest import records


def labels(name):
    return [r["label"] for r in records(name)]


def test_triggers_and_text_only_turns():
    rs = records("s-triggers")
    assert [(r["trigger"], r["label"]) for r in rs] == [
        ("member", "work"),            # answering a member is work
        ("agent", "coordination"),     # reply-only turn started by an agent
        ("self_reminder", "monitoring"),
        ("handoff", "coordination"),
        ("system", "monitoring"),      # [Isomux] ...
        ("system", "monitoring"),      # <task-notification>
        ("system", "monitoring"),      # "Your response above was cut off"
        ("other", "monitoring"),
    ]
    assert rs[1]["sender"] == "agent-100-aaaa"
    assert all(r["sender"] is None for i, r in enumerate(rs) if i != 1)


def test_reply_only_turn_started_by_agent_is_coordination():
    rs = records("s-reply-only-agent")
    assert [r["label"] for r in rs] == ["coordination", "coordination"]
    assert {r["sender"] for r in rs} == {"agent-100-aaaa"}


def test_mixed_command_is_split_half_half():
    rs = records("s-mixed-command")
    assert [r["label"] for r in rs] == ["mixed", "mixed", "coordination", "coordination"]
    for r in rs[:2]:
        assert r["tokens"]["work"] == pytest.approx(r["tokens"]["coordination"])
        assert r["cost"]["work"] == pytest.approx(r["cost"]["coordination"])
        assert r["tokens"]["work"] > 0


def test_member_facing_routes_are_work_and_messages_are_coordination():
    rs = records("s-member-routes")
    by_route = dict(zip(["preview-url", "read-file", "edit-file", "browser", "secret-requests",
                         "diff", "terminal-command", "messages"], [r["label"] for r in rs]))
    for route in ["preview-url", "read-file", "edit-file", "browser", "secret-requests"]:
        assert by_route[route] == "work", route
    assert by_route["messages"] == "coordination"


def test_member_routes_diff_and_terminal_command_are_work():
    assert labels("s-member-routes")[5:7] == ["work", "work"]


def test_subscription_context_usage_are_monitoring():
    rs = records("s-monitoring-routes")
    assert [r["label"] for r in rs] == ["monitoring"] * 3
    for r in rs:
        assert sum(r["tokens"].values()) == r["tokens"]["monitoring"]


def test_polling_stall():
    # sleep+check x3 (same answer), Monitor x2 (same answer), sleep+check with a new answer
    assert labels("s-polling-stall") == ["work", "stall", "stall", "work", "stall", "work"]


def test_waste_identical_result_and_failed_retry():
    assert labels("s-waste") == [
        "work", "waste",            # Read twice, same content
        "work", "waste", "waste",   # failed pytest, then two identical retries
        "work",                     # Read again, content changed
        "work",                     # one repeated + one new tool in a call: not waste
    ]


def test_stall_and_waste_keep_base_and_carry():
    r = records("s-waste")[1]
    assert r["tokens"]["work"] == 0
    assert r["tokens"]["waste"] > 0 and r["tokens"]["base_overhead"] > 0


def test_retry_after_fix_is_work():
    assert labels("s-retry-after-fix") == ["work", "work", "work"]


def test_near_duplicate_retry_after_error():
    assert labels("s-waste-near") == [
        "work",              # pytest fails
        "waste",             # nearly the same command, fails again
        "work",              # nearly the same again, but it passes: that was the fix
        "work", "waste",     # Edit fails, nearly the same Edit fails again
        "work",              # a different failing call is not a retry
        "work", "work",      # pytest on test_a, then on test_b: another test, not a retry
    ]


def test_reread_and_what_counts_as_a_change():
    assert labels("s-reread") == [
        "work",
        "waste",             # part of a file already read in full
        "waste",             # cat of the same file
        "work",              # git status && git log: read-only, changes nothing
        "waste",             # so this read repeats the first one
        "coordination",      # an office POST changes nothing in the workspace
        "waste",
        "work",              # git pull may change files
        "work",              # so reading again is work
        "work",              # context shrank (compaction): reading again is work
        "work", "work",      # Write, then read the new content
    ]


def test_refetch_and_repeated_search():
    assert labels("s-web") == [
        "work", "waste",           # same URL, other prompt
        "work", "waste", "work",   # same query up to case/spacing/punctuation; a different query
        "work",                    # same query after a context reset
    ]


def test_repeats_that_are_not_waste():
    assert labels("s-waste-exempt") == ["work"] * 7


def test_waste_rule_hits_are_counted():
    from tokensplit.waste import WasteTracker
    t = WasteTracker()
    results = {"a": ("h1", False, 1), "b": ("h2", False, 1)}
    call = lambda tid, q: {"input_all": 1000, "tools": [{"id": tid, "name": "WebSearch", "input": {"query": q}}]}
    assert t.label(call("a", "x y"), "work", results) == "work"
    assert t.label(call("b", "X, y!"), "work", results) == "waste"
    assert t.hits == {"research": 1}


def _web_calls(*steps):
    """Run WebFetch calls through a WasteTracker: steps are (input, result text, is_error)."""
    from tokensplit.waste import WasteTracker
    t, out = WasteTracker(), []
    for i, (inp, text, err) in enumerate(steps):
        results = {str(i): (str(hash(text)), err, len(text), text)}
        c = {"input_all": 1000, "tools": [{"id": str(i), "name": "WebFetch", "input": inp}]}
        out.append(t.label(c, "work", results))
    return out


def test_refetch_needs_the_same_page_part_and_a_good_first_fetch():
    u = "https://example.com/dir"
    assert _web_calls(({"url": u, "prompt": "a"}, "page", False),
                      ({"url": u, "prompt": "b", "offset": 3000}, "more", False),   # next part of the page
                      ({"url": u, "prompt": "c"}, "page again", False)) == ["work", "work", "waste"]
    # an outage reported as a normal result (HTTP 522): fetching again is a retry, not waste
    assert _web_calls(({"url": u, "prompt": "a"}, "The server returned HTTP 522. Retry-After: 120", False),
                      ({"url": u, "prompt": "a"}, "The server returned HTTP 522. Retry-After: 120", False),
                      ({"url": u, "prompt": "b"}, "page", False)) == ["work", "work", "work"]


@pytest.mark.parametrize("cmd, ro", [
    ("git status", True), ("git log --oneline | head", True), ("ls -la && cat a.txt", True),
    ("gh pr view 3 --json body", True), ("sed -n 1,5p f", True), ("grep -rn x . 2>/dev/null", True),
    ("FOO=1 cat f", True), ("sleep 30; gh pr checks 4", True),
    ("R=o/r; gh pr list -R $R --json number --jq '.[] | select(.n > 1); x'", True),  # quoted | ; >
    ("git commit -m 'a | b' && git push", False),
    ("gh pr list | while read n; do ci=$(gh api repos/o/r/runs --jq '.x'); echo $n; done 2>&1 | sed -E 's/a/b/'", True),
    ("for f in *.py; do wc -l $f; done", True), ("(cd sub && ls)", True), ("ls | xargs grep x", True),
    ("gh api repos/o/r/issues -f title=x", False), ("x=$(git push)", False), ("ls | xargs rm", False),
    ("git commit -am x", False), ("gh pr merge 3", False), ("sed -i s/a/b/ f", False),
    ("echo hi > f.txt", False), ("cat a | tee b", False), ("python3 -m pytest", False),
    ("find . -name x -delete", False), ("git branch -D old", False), ("npm install", False),
])
def test_read_only_commands(cmd, ro):
    from tokensplit.waste import read_only_command
    assert read_only_command(cmd) is ro


def test_skill_body_is_not_a_new_turn_and_interrupt_is_system():
    rs = records("s-skill")
    assert [(r["trigger"], r["label"]) for r in rs] == [
        ("member", "work"),        # Skill is neutral, but the turn did work
        ("member", "work"),        # still the member's turn after the skill body
        ("system", "monitoring"),  # [Request interrupted by user]
    ]


def test_spawning_a_subagent_is_coordination():
    assert labels("s-parent") == ["coordination"]


def test_subagent_file_turns_are_subagent_work():
    rs = records("s-parent/subagents/agent-a1")
    assert [(r["trigger"], r["label"]) for r in rs] == [("subagent", "work"), ("subagent", "work")]


def test_since_filter_drops_old_calls():
    assert records("s-triggers", since_ms=2**62) == []


def test_agent_message_with_checklist_is_coordination():
    rs = records("s-agent-checklist")
    assert [(r["trigger"], r["sender"], r["label"]) for r in rs] == [("agent", "agent-100-aaaa", "coordination")]
