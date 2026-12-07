# SPDX-License-Identifier: Apache-2.0
"""report.json may only hold an allowlisted shape: numbers, agent/room names and a timestamp.

From the privacy review on #12: parse_session builds a `desc` field from raw tool inputs.
It must never reach report.json. Adding a new key to the report is a deliberate change:
add it to the allowlist here in the same PR, and say in the PR why it holds no text.
"""
import re

import pytest

from conftest import TS as ts
from test_claude_code import claude_dir  # noqa: F401  (pytest fixture)

TOP = {"generated", "days", "quality", "groups", "pairs", "prices", "side_costs"}  # prices: price basis; side_costs (#3)
OPTIONAL_TOP = {"overrides", "window"}  # overrides: only with an overrides file (#9); window: only with --since/--until (#10)
# Present whenever a stall happened (#4): agent name, a tool/program label, numbers. Never the command.
IF_STALLS = {"stall_clusters"}
STALL = {"agent", "what", "count", "cost"}
WHAT = r"[A-Za-z_][\w.-]*(?:: [\w.+-]{1,30})?"
ISO = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?\+00:00"
ARG_TIME = r"\d{4}-\d\d-\d\d(?:T[\d:.]+(?:Z|[+-]\d\d:?\d\d)?)?"  # what --since/--until accept
QUALITY = {"sessions_total", "sessions_unmapped", "calls", "calls_unpriced", "sessions_housekeeping",
           "unpriced_models",
           "sessions_out_of_scope",  # with --scope mine (#19): a count
           "calls_agent_level", "otel_lines_unreadable", "otel_spans_unreadable"}  # --otel (#5): counts
MODEL_ID = r"[A-Za-z0-9<>._:@/\[\]-]{1,64}|other"  # unpriced_models keys: model ids only (#5)
GROUP = {"tokens", "cost", "calls"}
PAIR = {"cost", "tokens"}

# Every name the fixture office can produce (office API, Isomux log lines, placeholders).
AGENTS = {"Worker A", "Worker B", "Worker C", "Isomux chat summaries",
          "Unmapped (scripts, schedules, deleted agents)"}
ROOMS = {"Dev", "Dev (killed)", "?", "Isomux housekeeping"}


@pytest.fixture
def report(tmp_path, monkeypatch):
    return ts.run_profile(monkeypatch, tmp_path / "report.json")


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def top(report):
    return set(report) - IF_STALLS


def test_top_level_and_quality_keys(report):
    assert top(report) == TOP
    assert set(report["quality"]) <= QUALITY
    q = dict(report["quality"])
    models = q.pop("unpriced_models", {})
    assert all(number(v) for v in q.values())
    assert models, "fixture office has an unpriced model"
    for m, n in models.items():
        assert re.fullmatch(MODEL_ID, m) and number(n), m
    assert number(report["days"])
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", report["generated"])


def test_group_keys_are_only_names_and_values_only_numbers(report):
    for key, g in report["groups"].items():
        if key != "office":
            kind, _, rest = key.partition(":")
            if kind == "room":
                assert rest in ROOMS, key
            else:
                assert kind == "agent", key
                name, sep, room = rest.partition(" | ")
                assert sep and name in AGENTS and room in ROOMS, key
        assert set(g) == GROUP, key
        assert number(g["calls"])
        for part in ("tokens", "cost"):
            assert set(g[part]) == set(ts.BUCKETS), key
            assert all(number(v) for v in g[part].values()), key


OTHER = re.compile(r"other \(\d[\d,]* agents?\)")  # a sender's folded smaller pairs (#23)


def check_pairs(pairs):
    """Names and numbers only; returns how many rows are folded "<sender> -> other (N agents)" rows."""
    folded = 0
    for key, p in pairs.items():
        sender, sep, receiver = key.partition(" -> ")
        assert sep and sender in AGENTS, key
        if OTHER.fullmatch(receiver):
            folded += 1
            assert set(p) == PAIR | {"pairs"}, key
            assert isinstance(p["pairs"], int) and p["pairs"] >= 1, key
            assert receiver == f"other ({p['pairs']:,} agent{'' if p['pairs'] == 1 else 's'})", key
        else:
            assert receiver in AGENTS, key
            assert set(p) == PAIR, key
        assert all(number(v) for v in p.values()), key
    return folded


def check_pairs_keys(pairs):
    """For sources whose agent names come from the trace: only the pair keys and numbers."""
    for key, p in pairs.items():
        receiver = key.partition(" -> ")[2]
        assert set(p) == (PAIR | {"pairs"} if OTHER.fullmatch(receiver) else PAIR), key
        assert all(number(v) for v in p.values()), key


def test_pair_keys_are_only_names_and_values_only_numbers(report):
    assert report["pairs"], "fixture office should produce agent-to-agent pairs"
    assert check_pairs(report["pairs"]) == 0  # the fixture office is far below PAIRS_MAX


def test_folded_pair_rows_hold_only_names_and_numbers(tmp_path, monkeypatch):
    from tokensplit import pairs
    monkeypatch.setattr(pairs, "PAIRS_MAX", 1)
    r = ts.run_profile(monkeypatch, tmp_path / "report.json")
    assert check_pairs(r["pairs"]) >= 1, "PAIRS_MAX=1 should fold the fixture office's pairs"


def test_overrides_block_holds_only_config_values_and_counts(tmp_path, monkeypatch):
    """The overrides block repeats the user's own config (match strings and labels) and counts:
    no transcript text, and the config file's name without its directory."""
    import json
    from tokensplit import overrides
    cfg = tmp_path / "tokensplit.json"
    cfg.write_text(json.dumps({"routes": {"/api/tasks": "work"}, "tools": {"SendMessage": "work"},
                               "agents": {"Worker C": "waste"}}))
    r = ts.run_profile(monkeypatch, tmp_path / "report.json", args=["--config", str(cfg)])
    assert top(r) == TOP | {"overrides"}
    ov = r["overrides"]
    assert set(ov) == {"source", "count", "rules"}
    assert ov["source"] == "tokensplit.json"
    assert number(ov["count"]) and ov["count"] == len(ov["rules"]) == 3
    allowed = {"routes": overrides.ROUTE_LABELS, "tools": overrides.TOOL_LABELS, "agents": overrides.AGENT_BUCKETS}
    for rule in ov["rules"]:
        assert set(rule) == {"kind", "match", "label", "hits"}
        assert rule["kind"] in allowed and rule["label"] in allowed[rule["kind"]]
        assert rule["match"] in ("/api/tasks", "SendMessage", "Worker C")
        assert number(rule["hits"]) and rule["hits"] > 0


@pytest.mark.parametrize("args", [["--since", "2026-11-30", "--until", "2026-12-01"],
                                  ["--since", "2026-12-01"], ["--until", "2026-12-01T23:00Z"],
                                  ["--since", "2026-12-01", "--until", "2026-12-01"]])
def test_window_block_holds_only_times(tmp_path, monkeypatch, args):
    """The window block holds ISO times and a label built only from the --since/--until values."""
    r = ts.run_profile(monkeypatch, tmp_path / "report.json", days=3, args=args)
    assert top(r) == TOP | {"window"}
    w = r["window"]
    assert set(w) == {"since", "until", "label"}
    assert re.fullmatch(ISO, w["since"])
    assert w["until"] is None or re.fullmatch(ISO, w["until"])
    assert re.fullmatch(rf"(?:Since )?{ARG_TIME}(?: to {ARG_TIME})?|\d+ days to {ARG_TIME}", w["label"]), w["label"]


def test_stall_clusters_hold_only_names_labels_and_numbers(report):
    clusters = report["stall_clusters"]
    assert clusters, "fixture office has polling stalls"
    for c in clusters:
        assert set(c) == STALL
        name, sep, room = c["agent"].partition(" | ")
        assert sep and name in AGENTS and room in ROOMS, c["agent"]
        assert re.fullmatch(WHAT, c["what"]), c["what"]
        assert number(c["count"]) and number(c["cost"])


def test_no_desc_anywhere(report, tmp_path):
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                assert k not in ("desc", "text", "command", "prompt", "content"), k
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(report)
    assert '"desc"' not in (tmp_path / "report.json").read_text()


def test_prices_block_holds_only_price_file_values(tmp_path, monkeypatch):
    """The prices block repeats the price file's own date and source, the file's name without
    its directory, and model ids from that file: nothing from transcripts."""
    import json
    f = tmp_path / "my-prices.json"
    f.write_text(json.dumps({"as_of": "2027-01-01", "models": {"claude-opus-5-5": {
        "input": 1, "output": 1, "cache_read": 1, "cache_write_5m": 1, "cache_write_1h": 1}}}))
    r = ts.run_profile(monkeypatch, tmp_path / "report.json", args=["--prices", str(f)])
    assert set(r["prices"]) == {"as_of", "source", "file", "overridden_models"}
    assert r["prices"]["file"] == "my-prices.json"
    assert r["prices"]["as_of"] == "2027-01-01"
    assert r["prices"]["overridden_models"] == ["claude-opus-5-5"]
    assert str(tmp_path) not in json.dumps(r["prices"])
    # types: strings or null only, so no nested object can slip in
    for k in ("as_of", "source", "file"):
        assert r["prices"][k] is None or isinstance(r["prices"][k], str), k
    assert all(isinstance(m, str) for m in r["prices"]["overridden_models"])
    built_in = ts.run_profile(monkeypatch, tmp_path / "b.json")["prices"]
    assert all(isinstance(built_in[k], str) for k in ("as_of", "source", "file"))


def test_otel_report_holds_only_names_and_numbers(tmp_path):
    """--otel (#5): message content, tool arguments and results in spans never reach the report."""
    import json
    from test_otel import Trace, doc
    from tokensplit import otel, report_html
    canary = "CANARY-otel-7f3a"
    t = Trace("9" * 32)
    a = t.agent("agent-a", 0, 50)
    t.chat(1, a, gen_ai__input__messages=canary, gen_ai__output__messages=canary,
           gen_ai__system_instructions=canary)
    t.tool("search", 3, a, gen_ai__tool__call__arguments=canary, gen_ai__tool__call__result=canary,
           gen_ai__transfer__mode="pass_control", gen_ai__transfer__target__name="agent-b")
    t.chat(52, t.agent("agent-b", 51, 60), model=canary + " free text, not a model id")
    p = tmp_path / "t.json"
    p.write_text(json.dumps(doc(t)))
    r = json.loads(json.dumps(otel.build_report_otel([str(p)]), default=list))
    # side_costs come from Claude Code's cost records (#3): an OTel report has none
    assert top(r) == (TOP - {"side_costs"}) | {"source", "window"} and r["source"] == "otel"
    assert set(r["quality"]) <= QUALITY
    assert set(r["window"]) == {"since", "until", "label"} and re.fullmatch(ISO, r["window"]["since"])
    for g in r["groups"].values():
        assert set(g) == GROUP
    check_pairs_keys(r["pairs"])
    assert r["quality"]["unpriced_models"] == {"other": 1}  # free text in the model field is not kept
    assert canary not in json.dumps(r)
    assert canary not in report_html.render_html(r)


def test_side_costs_block_holds_only_numbers(report):
    """Side costs (#3) come from Claude Code's cost records: dollars and session counts only."""
    sc = report["side_costs"]
    assert set(sc) == {"cost", "web_search", "helper_calls", "sessions", "sessions_unverified"}
    assert all(number(v) for v in sc.values())


def test_claude_code_report_holds_only_names_and_numbers(claude_dir):  # noqa: F811
    """--claude-code (#7): the same allowlist plus "source" (#68); no prompt or tool text."""
    import json
    from test_claude_code import SECRET, report as cc_report
    from tokensplit import report_html
    r = cc_report(claude_dir)
    assert top(r) == TOP | {"source"} and r["source"] == "claude_code"
    assert set(r["quality"]) <= QUALITY
    for g in r["groups"].values():
        assert set(g) == GROUP
    check_pairs_keys(r["pairs"])
    assert SECRET not in json.dumps(r)
    assert SECRET not in report_html.render_html(r)


def test_openai_agents_report_holds_only_names_and_numbers():
    """--openai-agents (#6): same allowlist as --otel; prompts, outputs and tool I/O never reach it."""
    import json
    from test_openai_agents import CANARY, report, support_export
    r = report(support_export())
    assert top(r) == (TOP - {"side_costs"}) | {"source", "window"} and r["source"] == "openai_agents"
    assert set(r["quality"]) <= QUALITY
    for g in r["groups"].values():
        assert set(g) == GROUP
    check_pairs_keys(r["pairs"])
    assert CANARY not in json.dumps(r)
