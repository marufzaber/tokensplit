# SPDX-License-Identifier: Apache-2.0
"""`tokensplit doctor` (#28): recognize the input, say what is missing and how to fix it."""
import io, json, os, sys
from contextlib import redirect_stdout
from unittest import mock

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from tokensplit import cli, doctor, otel  # noqa: E402
from test_openai_agents import Export, gpt_export, support_export  # noqa: E402
from test_otel import Trace, agent_tool_trace, doc, office_trace  # noqa: E402

FIXTURE_HOME = os.path.join(HERE, "fixtures", "home")
CLAUDE_DIR = os.path.join(FIXTURE_HOME, ".isomux", "provider-homes", "p1", "claude")


def write(tmp_path, name, obj, lines=False):
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(o) for o in obj) + "\n" if lines else json.dumps(obj))
    return str(p)


def levels(result):
    return [lv for lv, _ in result.checks]


def text_of(result, level):
    return " ".join(t for lv, t in result.checks if lv == level)


# ---- recognizing the input ------------------------------------------------------------------

def test_detect(tmp_path):
    assert doctor.detect(FIXTURE_HOME) == ("isomux", FIXTURE_HOME)
    assert doctor.detect(os.path.join(FIXTURE_HOME, ".isomux"))[0] == "isomux"
    assert doctor.detect(CLAUDE_DIR) == ("claude_code", CLAUDE_DIR)
    assert doctor.detect(write(tmp_path, "t.json", doc(office_trace())))[0] == "otel"
    assert doctor.detect(write(tmp_path, "a.jsonl", support_export().items, lines=True))[0] == "openai_agents"
    session = os.path.join(CLAUDE_DIR, "projects", "-home-x", "s-worker.jsonl")
    assert doctor.detect(session)[0] == "transcript"
    assert doctor.detect(write(tmp_path, "x.json", {"hello": 1}))[0] is None
    assert doctor.detect(str(tmp_path / "nope"))[0] == "missing"
    folder = tmp_path / "traces"
    folder.mkdir()
    write(folder, "t.jsonl", [doc(office_trace())], lines=True)
    assert doctor.detect(str(folder))[0] == "otel"


@pytest.mark.parametrize("name, obj, says", [
    ("x.json", {"hello": 1}, "Not a format tokensplit reads"),
])
def test_unknown_input_fails_with_a_pointer(tmp_path, name, obj, says):
    r = doctor.run(write(tmp_path, name, obj))
    assert r.failed and says in r.text() and doctor.GUIDE in r.text() and doctor.GUIDE.startswith("https://")


def test_single_transcript_points_at_the_folder():
    r = doctor.run(os.path.join(CLAUDE_DIR, "projects", "-home-x", "s-worker.jsonl"))
    assert r.failed and "--claude-code" in r.text()


# ---- OpenTelemetry ---------------------------------------------------------------------------

def test_otel_ready(tmp_path):
    r = doctor.run(write(tmp_path, "t.json", doc(office_trace(), agent_tool_trace())))
    assert not r.failed and set(levels(r)) == {doctor.OK}
    assert r.text().endswith("Verdict: ready. Run: tokensplit report --otel " + str(tmp_path / "t.json") + "\n")


def test_otel_gaps_say_what_and_how(tmp_path):
    t = Trace("7" * 32)
    t.chat(1, None, model="llama-4-maverick")                       # no agent span, no hand-offs, unpriced
    r = doctor.run(write(tmp_path, "t.json", doc(t)))
    assert not r.failed
    warn = text_of(r, doctor.WARN)
    assert "No agent names" in warn and "invoke_agent" in warn
    assert "No hand-off markers" in warn
    assert "No prices for any model (llama-4-maverick)" in warn and "--prices my-prices.json" in warn
    assert "`tokensplit prices llama-4-maverick > my-prices.json`" in warn and "prices.json)" not in warn  # #69
    assert "usable, with 3 gaps" in r.text()


def test_otel_not_genai(tmp_path):
    span = {"traceId": "a" * 32, "spanId": "b" * 16, "name": "GET /", "startTimeUnixNano": "1",
            "endTimeUnixNano": "2", "attributes": [{"key": "http.method", "value": {"stringValue": "GET"}}]}
    r = doctor.run(write(tmp_path, "t.json", {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}))
    assert r.failed and "No GenAI spans" in text_of(r, doctor.FAIL)
    # #56: each OpenInference marker on its own survives the loader's allowlist (otel.KEEP_ATTRS) and
    # is recognized; the report does not count these spans, so FAIL is the right verdict
    for attrs in ([{"key": "openinference.span.kind", "value": {"stringValue": "LLM"}}],
                  [{"key": "llm.token_count.prompt", "value": {"intValue": "10"}},
                   {"key": "llm.token_count.completion", "value": {"intValue": "2"}}]):
        span["attributes"] = attrs
        assert all(otel.keep_attr(a["key"]) for a in attrs)
        r = doctor.run(write(tmp_path, "t.json", {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}))
        assert r.failed and "OpenInference" in text_of(r, doctor.FAIL), attrs


def test_otel_no_token_counts(tmp_path):
    t = Trace("8" * 32)
    a = t.agent("a", 0, 10)
    t.span("chat x", 1, 2, a, gen_ai__operation__name="chat")
    r = doctor.run(write(tmp_path, "t.json", doc(t)))
    assert r.failed and "No token counts" in text_of(r, doctor.FAIL)


def test_otel_older_usage_names_are_read(tmp_path):
    t = Trace("6" * 32)
    a = t.agent("a", 0, 10)
    t.span("chat x", 1, 2, a, gen_ai__operation__name="chat", gen_ai__request__model="claude-opus-5-5",
           gen_ai__usage__prompt_tokens=1000, gen_ai__usage__completion_tokens=100)
    p = write(tmp_path, "t.json", doc(t))
    r = doctor.run(p)
    assert not r.failed and "older gen_ai.usage.prompt_tokens" in r.text()
    report = otel.build_report_otel([p])
    assert sum(report["groups"]["office"]["tokens"].values()) == 1100


def test_otel_empty_file(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text("{broken\n")
    r = doctor.run(otel_paths=[str(p)])
    assert r.failed and "No spans found (1 unreadable lines)" in r.text()


# ---- OpenAI Agents SDK -----------------------------------------------------------------------

def test_openai_agents(tmp_path):
    r = doctor.run(write(tmp_path, "a.jsonl", support_export().items, lines=True))
    assert not r.failed
    assert "Response spans carry no model name" in text_of(r, doctor.WARN)
    assert "Hand-offs are marked" in text_of(r, doctor.OK)
    r = doctor.run(openai_paths=[write(tmp_path, "g.jsonl", gpt_export().items, lines=True)])
    assert "No prices for any model (llama-4-maverick)" in text_of(r, doctor.WARN)
    e = Export()
    e.span({"type": "agent", "name": "a"}, 0, 5)
    r = doctor.run(write(tmp_path, "n.jsonl", e.items, lines=True))
    assert r.failed and "No model-call spans" in r.text()


# ---- Claude Code and Isomux ------------------------------------------------------------------

def test_claude_code(tmp_path):
    r = doctor.run(claude_dir=CLAUDE_DIR)
    assert not r.failed and "sub-agent transcript" in r.text() and "Token usage present" in r.text()
    assert "claude-unknown-9" in text_of(r, doctor.WARN)          # the fixture's unpriced model
    r = doctor.run(claude_dir=str(tmp_path))
    assert r.failed and "No projects folder" in r.text()
    (tmp_path / "projects").mkdir()
    assert "No session transcripts" in doctor.run(claude_dir=str(tmp_path)).text()


def test_isomux(monkeypatch):
    monkeypatch.delenv("ISOMUX_AGENT_TOKEN", raising=False)
    r = doctor.run(isomux_home=FIXTURE_HOME)
    assert not r.failed and "ISOMUX_AGENT_TOKEN is not set" in text_of(r, doctor.WARN)
    assert "match an agent log" in r.text()
    monkeypatch.setenv("ISOMUX_AGENT_TOKEN", "t")
    with mock.patch.object(doctor, "_office_api", return_value=3):
        assert "Office API reachable: 3 live agents" in doctor.run(isomux_home=FIXTURE_HOME).text()
    with mock.patch.object(doctor, "_office_api", side_effect=OSError("down")):
        assert "Office API not reachable" in doctor.run(isomux_home=FIXTURE_HOME).text()


def test_isomux_missing(tmp_path):
    r = doctor.check_isomux(str(tmp_path))
    assert r.failed and "No Claude Code transcripts" in r.text()


def test_default_input(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    r = doctor.run()
    assert r.source == "agent logs" and r.failed  # nothing here: every source is listed (#79)


# ---- CLI and read-only -----------------------------------------------------------------------

def snapshot(root):
    return sorted((p, os.path.getsize(os.path.join(d, p))) for d, _, fs in os.walk(root) for p in fs)


def test_cli_exit_codes_and_read_only(tmp_path):
    p = write(tmp_path, "t.json", doc(office_trace()))
    before = snapshot(tmp_path), snapshot(FIXTURE_HOME)
    with redirect_stdout(io.StringIO()) as out:
        cli.main(["doctor", p])
    assert "Verdict: ready" in out.getvalue()
    with redirect_stdout(io.StringIO()), mock.patch.dict(os.environ, {"ISOMUX_AGENT_TOKEN": ""}):
        cli.main(["doctor", "--isomux", FIXTURE_HOME])
        cli.main(["doctor", "--claude-code", CLAUDE_DIR])
    assert (snapshot(tmp_path), snapshot(FIXTURE_HOME)) == before
    with pytest.raises(SystemExit) as e, redirect_stdout(io.StringIO()) as out:
        cli.main(["doctor", str(tmp_path / "missing.json")])
    assert e.value.code == 1 and "no such file or folder" in out.getvalue()


def test_no_argument_finds_the_office_as_report_does(monkeypatch, tmp_path):
    """doctor with no argument decides "Isomux office" with the same lookups as `report` (#73 QA)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(doctor, "claude_projects", lambda home=None: [str(tmp_path / "x")])
    seen = []
    monkeypatch.setattr(doctor, "check_isomux", lambda home: seen.append(home) or "office")
    assert doctor.run() == "office" and seen == [str(tmp_path)]


def test_no_data_lists_every_source_like_report(monkeypatch, tmp_path, capsys):
    """Neither an office nor ~/.claude/projects: doctor lists each source, as report does (#79)."""
    from tokensplit import cli
    monkeypatch.setenv("HOME", str(tmp_path))
    r = doctor.run()
    assert r.failed
    text = r.text()
    for flag in ("--claude-code", "--openai-agents", "--otel", "tokensplit record"):
        assert flag in text
    for jargon in ("Isomux", "office", "ISOMUX_AGENT_TOKEN"):
        assert jargon not in text
    with pytest.raises(SystemExit):
        cli.main(["report", "--no-config"])
    err = capsys.readouterr().err
    for line in doctor.source_lines("report"):
        assert line in err


def test_empty_claude_folder_still_gets_the_claude_code_check(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude" / "projects").mkdir(parents=True)
    r = doctor.run()
    assert r.source == "Claude Code sessions" and "No session transcripts" in r.text()
