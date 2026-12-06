# SPDX-License-Identifier: Apache-2.0
"""Work signal outside office API calls (#30, #31): patterns from the label-accuracy review (#26).
Synthetic commands and sessions only."""
import json

import pytest

from tokensplit import attribute
from tokensplit.classify import classify_tool, does_work

API = 'curl -s -X POST "localhost:4000/api/agents/agent-1-aaaa/messages" -H "Authorization: Bearer $T" '
USAGE = 'curl -s localhost:4000/api/agents/agent-1-aaaa/context -H "Authorization: Bearer $T"'


def bash(cmd):
    return {"name": "Bash", "input": {"command": cmd}}


@pytest.mark.parametrize("cmd, label", [
    # #31: words in a heredoc message body are data, not commands
    (API + "--data-binary @- <<'EOF'\nPR is green: pytest passed, git push done, npm audit clean.\nEOF", "coordination"),
    (API + '--data-binary @- <<"MSG"\nplease run make and cargo test\nMSG', "coordination"),
    (API + "--data-binary @- <<-EOF\n\tgit status looks fine\n\tEOF", "coordination"),
    (API + "--data-binary @- <<'EOF'\nrun gh pr merge when ready", "coordination"),       # unterminated
    # ... but a real command next to the message still counts
    ("git push origin x && " + API + "--data-binary @- <<'EOF'\npushed\nEOF", "mixed"),
    ("python3 - <<'EOF'\nprint(1)\nEOF\n" + API + "-d '{}'", "mixed"),                # the script runs
    ("git commit -F - <<'EOF'\nfix\nEOF\n" + API + "-d '{}'", "mixed"),
    # #30: a usage/context check inside a command that does project work is work
    (USAGE + "; python3 analyze.py results.csv", "work"),
    (USAGE + " && git push origin main", "work"),
    ("sqlite3 db.sqlite 'select 1'; " + USAGE, "work"),
    # ... a usage check alone, or only formatted, is monitoring
    (USAGE, "monitoring"),
    (USAGE + " | python3 -m json.tool", "monitoring"),
    (USAGE + " | python3 -c 'import json,sys; print(json.load(sys.stdin))'", "monitoring"),
    (USAGE + "; cat <<'EOF'\nremember to run pytest\nEOF", "monitoring"),
])
def test_bash_labels(cmd, label):
    assert classify_tool(bash(cmd)) == label


def test_does_work_ignores_heredoc_and_api_formatting():
    assert not does_work(API + "--data-binary @- <<'EOF'\ngit\nEOF")
    assert does_work("npm test")
    assert not does_work(USAGE + " | python3 -m json.tool")


def write_session(path, commands):
    lines = [{"type": "user", "message": {"role": "user", "content": "[Sam] go"}}]
    for i, cmd in enumerate(commands):
        lines.append({"type": "assistant", "timestamp": f"2026-12-04T10:00:{i:02d}Z",
                      "message": {"id": f"m{i}", "model": "claude-opus-5-5",
                                  "usage": {"input_tokens": 1000 + 100 * i, "output_tokens": 50},
                                  "content": [{"type": "tool_use", "id": f"t{i}", "name": "Bash",
                                               "input": {"command": cmd}}]}})
        lines.append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": f"ok {i}"}]}})
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return str(path)


def test_session_labels(tmp_path):
    p = write_session(tmp_path / "s.jsonl", [
        API + "--data-binary @- <<'EOF'\ntests pass, git is clean\nEOF",   # message only
        USAGE + "; python3 merge.py a.csv b.csv",                          # usage check + work
        USAGE,                                                              # usage check only
    ])
    labels = [r["label"] for r in attribute.parse_session(p, 0)]
    # a member's turn: the usage-only call is monitoring by its tool, the others as above
    assert labels == ["coordination", "work", "monitoring"]


@pytest.mark.parametrize("cmd, label", [
    # QA on #39: a heredoc fed to an interpreter is a script that runs; its commands count
    ("bash <<'EOF'\ncd /w && git pull\nEOF\n" + API + "-d '{}'", "mixed"),
    ("sh -s <<'EOF'\ngit push origin x\nEOF\n" + API + "-d '{}'", "mixed"),
    ("python3 -I - <<'EOF'\nimport subprocess; subprocess.run(['git', 'push'])\nEOF\n" + API + "-d '{}'", "mixed"),
    ("cd /w && /usr/bin/env bash <<EOF\nmake test\nEOF\n" + API + "-d '{}'", "mixed"),
    ("ssh host <<'EOF'\ngit pull\nEOF\n" + API + "-d '{}'", "mixed"),
    # but a message to an agent, or text written to a file, is not commands
    ("cat > notes.md <<'EOF'\nrun pytest later\nEOF\n" + API + "-d '{}'", "coordination"),
    # here-strings and shifts are not heredocs: they must not hide the rest of the command
    ("read -r x <<< \"$v\"; git push && " + API + "-d '{}'", "mixed"),
    ("echo $((1 << 3)); git push && " + API + "-d '{}'", "mixed"),
])
def test_heredoc_feeding_an_interpreter_counts(cmd, label):
    assert classify_tool(bash(cmd)) == label


# ---- #42: remaining heredoc / quoted-text cases ------------------------------------------------

@pytest.mark.parametrize("cmd, label", [
    # 1. wrappers before the interpreter
    ("timeout 600 bash <<'EOF'\npytest -q\nEOF\n" + API + "-d '{}'", "mixed"),
    ("nohup nice -n 10 bash <<'EOF'\nmake\nEOF\n" + API + "-d '{}'", "mixed"),
    ("timeout -s KILL 60 sh <<'EOF'\ngit pull\nEOF\n" + API + "-d '{}'", "mixed"),
    ("sudo -u build bash <<'EOF'\ncargo build\nEOF\n" + API + "-d '{}'", "mixed"),
    # 2. versioned interpreter
    ("python3.12 - <<'EOF'\nimport subprocess; subprocess.run(['git', 'push'])\nEOF\n" + API + "-d '{}'", "mixed"),
    # 3. heredoc piped into an interpreter
    ("cat <<'EOF' | bash\ngit pull\nEOF\n" + API + "-d '{}'", "mixed"),
    # 4. echo/printf text is not commands
    (USAGE + "; echo 'use uv later'", "monitoring"),
    (API + "-d '{}'; echo \"git is clean\"", "coordination"),
    (API + "-d '{}'; printf '%s\\n' 'pytest passed'", "coordination"),
    # 5. sudo is a wrapper, not an interpreter: tee writes text
    ("sudo tee /etc/motd <<'EOF'\nuse git\nEOF\n" + API + "-d '{}'", "coordination"),
    # 6. a message heredoc nested in an interpreter heredoc is text
    ("bash <<'OUTER'\n" + API + "--data-binary @- <<'EOF'\nrun pytest\nEOF\nOUTER", "coordination"),
    # ... while real commands still count
    ("bash -c \"git pull\" && " + API + "-d '{}'", "mixed"),
    ("echo done && git push && " + API + "-d '{}'", "mixed"),
    ("echo \"sha $(git rev-parse HEAD)\"; " + API + "-d '{}'", "mixed"),
    ("printf \"%s\" \"$(python3 -m pytest -q)\"; " + API + "-d '{}'", "mixed"),
    ("echo \"sha `git rev-parse HEAD`\"; " + API + "-d '{}'", "mixed"),
    (API + "-d '{}'; echo \"cost \\$(5) at $HOME\"", "coordination"),
    ("bash <<'OUTER'\ngit pull\n" + API + "--data-binary @- <<'EOF'\nrun pytest\nEOF\nOUTER", "mixed"),
])
def test_remaining_heredoc_cases(cmd, label):
    assert classify_tool(bash(cmd)) == label
