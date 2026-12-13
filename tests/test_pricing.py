# SPDX-License-Identifier: Apache-2.0
"""Cost math and the price table (#6): prices.json, user overrides, the long-prompt rate card."""
import json

import pytest

from conftest import TS as ts

P = ts.pricing
M = 1e6


def write(tmp_path, table, name="prices.json"):
    f = tmp_path / name
    f.write_text(json.dumps(table))
    return str(f)


def test_builtin_table_is_dated_and_complete():
    t = P.load_prices()
    assert t["as_of"] and t["source"] and t["file"] == "built-in"
    for model, r in t["models"].items():
        assert set(P.RATE_KEYS) <= set(r), model


def test_every_rate_kind_in_one_call():
    u = {"input_tokens": 1000, "output_tokens": 2000, "cache_read_input_tokens": 3000,
         "cache_creation_input_tokens": 9000,
         "cache_creation": {"ephemeral_5m_input_tokens": 4000, "ephemeral_1h_input_tokens": 5000}}
    inp, out = P.cost_parts("claude-opus-5-5", u)
    assert inp == pytest.approx((1000 * 4 + 3000 * 0.2 + 4000 * 5 + 5000 * 8) / M)
    assert out == pytest.approx(2000 * 20 / M)
    assert P.cost("claude-opus-5-5", u) == pytest.approx(inp + out)


def test_matches_a_claude_code_cost_record():
    """Totals from one Claude Code cost-state record (modelUsage for claude-opus-5-5): Claude Code
    recorded $1.1839642, of which $0.10 is 10 web searches at $10 per 1,000."""
    u = {"input_tokens": 112838, "output_tokens": 13728, "cache_read_input_tokens": 373941,
         "cache_creation_input_tokens": 35408,
         "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 35408}}
    assert P.cost("claude-opus-5-5", u) + 10 * 10 / 1000 == pytest.approx(1.1839642, abs=1e-9)


def test_sonnet_5_5_matches_a_claude_code_cost_record():
    """Cache reads on Claude Sonnet 5.5 are 0.05x input ($0.10), as Claude Code records them (#66)."""
    u = {"input_tokens": 4, "output_tokens": 882, "cache_read_input_tokens": 64654,
         "cache_creation_input_tokens": 45689,
         "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 45689}}
    assert P.cost("claude-sonnet-5-5", u) == pytest.approx(0.1980494, abs=1e-9)


# Every Claude model id Claude Code and the API have used since Claude 3.5, aliases and dated forms (#66),
# with (input, output, cache read) per million tokens.
CLAUDE_IDS = {
    "claude-fable-5-2": (8, 40, 0.2), "claude-mythos-5-2": (8, 40, 0.2),
    "claude-fable-5-1": (10, 50, 0.25), "claude-mythos-5-1": (10, 50, 0.25),
    "claude-fable-5": (10, 50, 1), "claude-mythos-5": (10, 50, 1),
    "claude-opus-5-5": (4, 20, 0.2), "claude-opus-5": (5, 25, 0.5),
    "claude-opus-4-8": (5, 25, 0.5), "claude-opus-4-7": (5, 25, 0.5), "claude-opus-4-6": (5, 25, 0.5),
    "claude-opus-4-5": (5, 25, 0.5), "claude-opus-4-5-20251101": (5, 25, 0.5),
    "claude-opus-4-1": (15, 75, 1.5), "claude-opus-4-1-20250805": (15, 75, 1.5),
    "claude-opus-4-0": (15, 75, 1.5), "claude-opus-4-20250514": (15, 75, 1.5),
    "claude-3-opus-20240229": (15, 75, 1.5), "claude-3-opus-latest": (15, 75, 1.5),
    "claude-sonnet-5-5": (2, 10, 0.1), "claude-sonnet-5": (2, 10, 0.2), "claude-sonnet-4-6": (3, 15, 0.3),
    "claude-sonnet-4-5": (3, 15, 0.3), "claude-sonnet-4-5-20250929": (3, 15, 0.3),
    "claude-sonnet-4-0": (3, 15, 0.3), "claude-sonnet-4-20250514": (3, 15, 0.3),
    "claude-3-7-sonnet-20250219": (3, 15, 0.3), "claude-3-7-sonnet-latest": (3, 15, 0.3),
    "claude-3-5-sonnet-20241022": (3, 15, 0.3), "claude-3-5-sonnet-20240620": (3, 15, 0.3),
    "claude-haiku-5-5": (0.1, 0.5, 0.01), "claude-haiku-4-5": (1, 5, 0.1), "claude-haiku-4-5-20251001": (1, 5, 0.1),
    "claude-3-5-haiku-20241022": (0.8, 4, 0.08), "claude-3-5-haiku-latest": (0.8, 4, 0.08),
    "claude-3-haiku-20240307": (0.25, 1.25, 0.03),
}


@pytest.mark.parametrize("model", sorted(CLAUDE_IDS))
def test_every_claude_model_since_3_5_has_its_list_price(model):
    p = P.model_prices(model)
    assert p is not None, model
    assert (p["input"], p["output"], p["cache_read"]) == pytest.approx(CLAUDE_IDS[model])
    if model != "claude-3-haiku-20240307":  # Haiku 3: $0.30, listed as is
        assert p["cache_write_5m"] == pytest.approx(1.25 * p["input"])  # 5-minute writes: 1.25x input
    assert p["cache_write_1h"] == pytest.approx(2 * p["input"])     # 1-hour writes: 2x input


@pytest.mark.parametrize("model", ["claude-opus-4-9", "claude-sonnet-4-7", "claude-opus-4", "claude-4"])
def test_unknown_ids_are_not_priced_by_a_short_prefix(model):
    """Opus 4 and Sonnet 4 are listed by dated id and -0 alias, so an unknown 4.x id gets no price."""
    assert P.model_prices(model) is None


@pytest.mark.parametrize("model", ["claude-sonnet-4-5-20250929", "claude-sonnet-4-20250514"])
def test_sonnet_4_long_context_above_200k(model):
    """Sonnet 4 / 4.5 with the 1M context window: above 200K prompt tokens, input 2x and output 1.5x."""
    short = {"input_tokens": 200_000, "output_tokens": 1000}
    long = {"input_tokens": 200_001, "output_tokens": 1000}
    assert P.cost(model, short) == pytest.approx((200_000 * 3 + 1000 * 15) / M)
    assert P.cost(model, long) == pytest.approx((200_001 * 6 + 1000 * 22.5) / M)


@pytest.mark.parametrize("cache_read, long", [(99_990, False), (99_991, True)])
def test_haiku_long_prompt_rate_card(cache_read, long):
    """Prompt = input + cache read + cache write; above 100,000 every rate is 5x."""
    u = {"input_tokens": 5, "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": 5,
         "output_tokens": 1000}
    base = 5 if long else 1
    inp, out = P.cost_parts("claude-haiku-5-5", u)
    assert inp == pytest.approx(base * (5 * 0.10 + cache_read * 0.01 + 5 * 0.125) / M)
    assert out == pytest.approx(base * 1000 * 0.50 / M)


def test_long_prompt_output_cost_reaches_the_buckets(tmp_path):
    """attribute charges output at the long-prompt rate too, so buckets add up to the call's cost."""
    f = tmp_path / "s.jsonl"
    u = {"input_tokens": 0, "cache_read_input_tokens": 150_000, "cache_creation_input_tokens": 0,
         "output_tokens": 1000}
    f.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user", "content": "[Owner] go"}},
        {"type": "assistant", "timestamp": "2026-12-01T10:00:00Z",
         "message": {"id": "m1", "model": "claude-haiku-5-5", "usage": u, "content": [{"type": "text", "text": "hi"}]}},
    ]) + "\n")
    (r,) = list(ts.parse_session(str(f), 0))
    assert sum(r["cost"].values()) == pytest.approx((150_000 * 0.05 + 1000 * 2.50) / M)


def test_dated_ids_use_the_longest_matching_entry(tmp_path):
    t = P.load_prices()
    t["models"] = {"claude-opus-5": dict(t["models"]["claude-opus-5"]),
                   "claude-opus-5-5": dict(t["models"]["claude-opus-5-5"])}  # shorter key first
    P.set_prices(t)
    assert P.price_by_prefix("claude-opus-5-5-20261201")[0] == 4
    assert P.price_by_prefix("claude-opus-5-20260101")[0] == 5
    assert P.cost("gpt-x", {"input_tokens": 1}) is None
    assert P.price_by_prefix(None) is None


def test_user_file_replaces_listed_models_only(tmp_path):
    path = write(tmp_path, {"as_of": "2027-02-01", "models": {
        "claude-opus-5-5": {"input": 1, "output": 2, "cache_read": 0.1, "cache_write_5m": 1.25, "cache_write_1h": 2},
        "my-model": {"input": 3, "output": 3, "cache_read": 3, "cache_write_5m": 3, "cache_write_1h": 3}}})
    P.set_prices(P.load_prices(path))
    assert P.cost("claude-opus-5-5", {"input_tokens": M}) == pytest.approx(1)
    assert P.cost("my-model", {"output_tokens": M}) == pytest.approx(3)
    assert P.cost("claude-sonnet-5-5", {"input_tokens": M}) == pytest.approx(2)  # built-in kept
    b = P.basis()
    assert b == {"as_of": "2027-02-01", "source": None, "file": "prices.json",
                 "overridden_models": ["claude-opus-5-5", "my-model"]}


def test_user_file_without_date_or_source_is_undated(tmp_path):
    """The built-in date must not describe prices the user supplied."""
    P.set_prices(P.load_prices(write(tmp_path, {"models": {}})))
    assert P.basis()["as_of"] is None and P.basis()["source"] is None
    from tokensplit.report_html import price_note
    assert "undated" in price_note({"prices": P.basis()})


def test_builtin_table_ignores_user_prices(tmp_path):
    free = {m: {k: 0 for k in P.RATE_KEYS} for m in P.load_prices()["models"]}
    P.set_prices(P.load_prices(write(tmp_path, {"models": free})))
    u = {"input_tokens": M}
    assert P.cost("claude-opus-5-5", u) == 0
    assert P.cost("claude-opus-5-5", u, P.BUILTIN) == pytest.approx(4)


@pytest.mark.parametrize("table, msg", [
    ({"models": []}, "'models' object"),
    ({"as_of": {"x": 1}, "models": {}}, "'as_of' must be a string"),
    ({"source": 3, "models": {}}, "'source' must be a string"),
    ({"web_search_per_1k": "ten", "models": {}}, "'web_search_per_1k' must be a number"),
    ({"models": {"x": {"input": 1}}}, "'output' must be a number"),
    ({"models": {"x": {"input": "1", "output": 1, "cache_read": 1, "cache_write_5m": 1, "cache_write_1h": 1}}},
     "'input' must be a number"),
    ({"models": {"x": {"input": -1, "output": 1, "cache_read": 1, "cache_write_5m": 1, "cache_write_1h": 1}}},
     "'input' must be a number >= 0"),
    ({"models": {"x": {"input": 1, "output": 1, "cache_read": 1, "cache_write_5m": 1, "cache_write_1h": 1,
                       "long_context": {"input": 1, "output": 1, "cache_read": 1, "cache_write_5m": 1,
                                        "cache_write_1h": 1}}}}, "above_prompt_tokens"),
])
def test_bad_price_files_are_refused(tmp_path, table, msg):
    with pytest.raises(P.PricesError, match=msg):
        P.load_prices(write(tmp_path, table))


def test_missing_or_broken_file(tmp_path):
    with pytest.raises(P.PricesError, match="No such file"):
        P.load_prices(str(tmp_path / "nope.json"))
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    with pytest.raises(P.PricesError, match="not valid JSON"):
        P.load_prices(str(bad))


def test_cli_reports_a_bad_price_file_as_a_usage_error(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        ts.run_profile(monkeypatch, tmp_path / "r.json", args=["--prices", str(tmp_path / "nope.json")])
    assert e.value.code == 2
    assert "nope.json" in capsys.readouterr().err


def test_cli_prices_change_dollars_and_are_restored(tmp_path, monkeypatch):
    base = ts.run_profile(monkeypatch, tmp_path / "a.json")
    free = {m: {k: 0 for k in P.RATE_KEYS} for m in P.load_prices()["models"]}
    r = ts.run_profile(monkeypatch, tmp_path / "b.json", args=["--prices", write(tmp_path, {"models": free})])
    assert sum(base["groups"]["office"]["cost"].values()) > 0
    assert sum(r["groups"]["office"]["cost"].values()) == 0
    assert r["groups"]["office"]["tokens"] == base["groups"]["office"]["tokens"]
    assert P.basis()["file"] == "built-in"  # the CLI put the built-in table back


def test_report_states_the_price_basis(tmp_path, monkeypatch):
    r = ts.run_profile(monkeypatch, tmp_path / "r.json")
    assert r["prices"]["file"] == "built-in" and r["prices"]["as_of"]
    from tokensplit.report_html import price_note
    note = price_note(r)
    assert "built-in price table" in note and r["prices"]["as_of"] in note
    assert "overridden" not in note
    r["prices"]["overridden_models"] = ["m1"]; r["prices"]["file"] = "p.json"
    assert "price file p.json" in price_note(r) and "1 model overridden: m1" in price_note(r)
    assert price_note({}) == "Dollars use list API prices."


def test_prices_command_writes_a_file_to_fill_in(tmp_path, capsys):
    """`tokensplit prices MODEL ...` prints a --prices file with those models at 0, ready to fill in (#69)."""
    from tokensplit import cli
    cli.main(["prices", "llama-4-maverick", "mistral-large-3"])
    out, err = capsys.readouterr()
    t = json.loads(out)
    assert set(t["models"]) == {"llama-4-maverick", "mistral-large-3"}
    assert all(r == dict.fromkeys(P.RATE_KEYS, 0) for r in t["models"].values())
    assert "fill in" in err and "--prices" in err
    t["models"]["llama-4-maverick"].update(input=2, output=8)  # what a user fills in
    loaded = P.load_prices(write(tmp_path, t, "my-prices.json"))
    assert P.cost("llama-4-maverick", {"input_tokens": 1_000_000, "output_tokens": 1_000_000}, loaded) == pytest.approx(10)


def test_prices_command_without_models_prints_the_builtin_table(capsys):
    from tokensplit import cli
    cli.main(["prices"])
    t = json.loads(capsys.readouterr().out)
    assert t["models"] == P.load_prices()["models"] and t["as_of"] == P.load_prices()["as_of"]


def test_prices_command_fills_in_known_models(capsys):
    """Models the built-in table knows come with their rates; the others with 0 (#74 QA)."""
    from tokensplit import cli
    cli.main(["prices", "claude-sonnet-5-5", "llama-4-maverick"])
    out, err = capsys.readouterr()
    t = json.loads(out)
    assert t["models"]["claude-sonnet-5-5"] == P.load_prices()["models"]["claude-sonnet-5-5"]
    assert t["models"]["llama-4-maverick"] == dict.fromkeys(P.RATE_KEYS, 0)
    assert t["as_of"] == "YYYY-MM-DD"
    assert "filled in for claude-sonnet-5-5" in err and "fill in each rate for llama-4-maverick" in err
    cli.main(["prices", "claude-opus-5-5-20261201"])  # dated id: prefix match
    t = json.loads(capsys.readouterr().out)
    assert t["models"]["claude-opus-5-5-20261201"]["input"] == 4 and t["as_of"] == P.load_prices()["as_of"]


def test_placeholder_date_in_a_price_file_warns(tmp_path, capsys):
    P.load_prices(write(tmp_path, {"as_of": "YYYY-MM-DD", "models": {}}, "mine.json"))
    assert "mine.json: as_of 'YYYY-MM-DD' is not a date" in capsys.readouterr().err
    P.load_prices(write(tmp_path, {"as_of": "2027-01-01", "models": {}}, "ok.json"))
    assert capsys.readouterr().err == ""


def test_own_prices_are_named_in_the_summary_and_header(tmp_path, monkeypatch):
    """With --prices, dollars are not only list API prices; the summary and header say whose (#74 QA)."""
    from tokensplit.summary import summary_lines
    from tokensplit import report_html
    r = ts.run_profile(monkeypatch, tmp_path / "r.json",
                       args=["--prices", write(tmp_path, {"as_of": "2027-01-01", "models": {}}, "mine.json")])
    assert "at list API prices and mine.json" in summary_lines(r)[0]
    doc = report_html.render_html(r)
    assert "Dollars use the prices in the price file mine.json (laid over the built-in table)" in doc
    r.pop("side_costs")  # the header names the prices when there is no side-cost line
    assert "at list API prices and mine.json" in report_html.render_html(r)
    from tokensplit.quality import data_quality
    cost = next(e["text"] for e in data_quality(r)["estimates"] if e["key"] == "cost")
    assert "list API prices from the price table and mine.json" in cost
    base = ts.run_profile(monkeypatch, tmp_path / "b.json")
    assert "at list API prices," in summary_lines(base)[0]
    assert "Dollars use list API prices from the built-in price table" in report_html.render_html(base)


def test_own_prices_are_named_in_a_trace_report_estimate(tmp_path):
    from tokensplit import otel
    from tokensplit.quality import data_quality
    from test_otel import doc, office_trace
    f = tmp_path / "t.json"
    f.write_text(json.dumps(doc(office_trace())))
    P.set_prices(P.load_prices(write(tmp_path, {"as_of": "2027-01-01", "models": {}}, "mine.json")))
    r = json.loads(json.dumps(otel.build_report_otel([str(f)]), default=list))
    cost = next(e["text"] for e in data_quality(r)["estimates"] if e["key"] == "cost")
    assert cost.startswith("Dollars use list API prices from the price table and mine.json;")


# OpenAI and Gemini list prices (#86): (input, output, cache read) per million tokens, as on the
# providers' pages on the table's date; dated snapshot ids and the "models/" prefix resolve too.
OTHER_IDS = {
    "gpt-6.3-astra": (8, 40, 0.4), "gpt-6-luna": (0.1, 0.5, 0.01), "gpt-5.6-sol": (5, 30, 0.5),
    "gpt-5.5": (5, 30, 0.5), "gpt-5.5-pro": (30, 180, 30), "gpt-5.4": (2.5, 15, 0.25),
    "gpt-5.4-mini": (0.75, 4.5, 0.075), "gpt-5.4-mini-2026-03-17": (0.75, 4.5, 0.075),
    "gpt-5.2": (1.75, 14, 0.175), "gpt-5.3-codex": (1.75, 14, 0.175), "gpt-4.1": (2, 8, 0.5),
    "gpt-4.1-2025-04-14": (2, 8, 0.5), "gpt-4o-mini": (0.15, 0.6, 0.075),
    "gemini-4-carbon": (4, 20, 0.2), "gemini-4-hydrogen": (1.5, 7.5, 0.075),
    "gemini-3.1-pro-preview": (2, 12, 0.2), "models/gemini-3.1-pro-preview": (2, 12, 0.2),
    "openai/gpt-4.1": (2, 8, 0.5), "google/gemini-4-carbon": (4, 20, 0.2), "gemini/gemini-4-neon": (3, 15, 0.15),
    "anthropic/claude-opus-5-5": (4, 20, 0.2),
    "gemini-3-flash-preview": (0.5, 3, 0.05), "gemini-2.5-flash-lite": (0.1, 0.4, 0.01),
}


@pytest.mark.parametrize("model", sorted(OTHER_IDS))
def test_openai_and_gemini_list_prices(model):
    p = P.model_prices(model)
    assert p is not None, model
    assert (p["input"], p["output"], p["cache_read"]) == pytest.approx(OTHER_IDS[model])


def test_every_dated_claude_id_still_resolves_under_strict_matching():
    """#86 made prefix matching strict (only a date or version suffix may follow an entry's id).
    Every Claude id in CLAUDE_IDS that is not itself an entry must still find its price that way."""
    models = P.load_prices()["models"]
    by_prefix = [m for m in CLAUDE_IDS if m not in models]
    assert len(by_prefix) >= 10  # dated (-20250805) and -latest forms
    for m in by_prefix:
        assert P.model_prices(m) is not None, m


@pytest.mark.parametrize("model, base", [("claude-opus-4-6[1m]", "claude-opus-4-6"),
                                         ("claude-sonnet-5-5[1m]", "claude-sonnet-5-5"),
                                         ("claude-sonnet-4-5-20250929[1m]", "claude-sonnet-4-5")])
def test_context_window_tag_is_ignored(model, base):
    """Claude Code names 1M-context models with a "[1m]" tag (#90 QA): the base model's price."""
    assert P.model_prices(model) is P.model_prices(base)


def test_a_one_digit_suffix_is_not_a_version():
    """claude-sonnet-5-5-x must never fall back to claude-sonnet-5 (one digit is a model number)."""
    assert P.model_prices("claude-sonnet-5-5-x") is None
    assert P.model_prices("gemini-2.0-flash-001") is None  # 3+ digits is a version, but no gemini-2.0-flash entry


@pytest.mark.parametrize("model", ["gpt-4.1-nano", "gpt-5", "gpt-5.4-codex", "o3", "claude-opus-4-10",
                                   "gemini-2.5-pro", "gemini-3.1-pro-preview-x"])
def test_a_variant_never_takes_its_parents_price(model):
    """Only a date or version suffix may follow an entry's id; gpt-4.1-nano is not gpt-4.1 (#86)."""
    assert P.model_prices(model) is None


def test_openai_without_listed_writes_charges_writes_at_input():
    """No cache-write price on the page (gpt-5.4): writes cost the input price; 30m writes where listed."""
    w = {"cache_creation_input_tokens": 100_000}  # under the 272K long-context line
    assert P.cost("gpt-5.4", w) == pytest.approx(100_000 * 2.5 / M)
    assert P.cost("gpt-6.1-terra", w) == pytest.approx(100_000 * 1.25 / M)  # 30-minute write: 1.25x input
    assert P.cost("gpt-5.5-pro", {"cache_read_input_tokens": 100_000}) == pytest.approx(100_000 * 30 / M)


@pytest.mark.parametrize("model, at, rate", [("gpt-5.4", 272_000, 2.5), ("gpt-5.4", 272_001, 5),
                                             ("gemini-3.1-pro-preview", 200_000, 2),
                                             ("gemini-3.1-pro-preview", 200_001, 4)])
def test_openai_and_gemini_long_context(model, at, rate):
    assert P.cost(model, {"input_tokens": at}) == pytest.approx(at * rate / M)


def _ms(day):
    from datetime import datetime, timezone
    return int(datetime.fromisoformat(day + "T12:00:00").replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_dated_price_changes_follow_the_call_time():
    """Gemini 3.8 Flash doubles on 2027-01-01; Gemini 4 cache writes cost 1.25x from 2027-01-12."""
    u = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
    assert P.cost("gemini-3.8-flash", u, at_ms=_ms("2026-12-31")) == pytest.approx(0.75 + 3.75)
    assert P.cost("gemini-3.8-flash", u, at_ms=_ms("2027-01-01")) == pytest.approx(1.5 + 7.5)
    assert P.cost("gemini-3.8-flash", u) == pytest.approx(0.75 + 3.75)  # no call time: the entry's rates
    w = {"cache_creation_input_tokens": 1_000_000}
    assert P.cost("gemini-4-carbon", w, at_ms=_ms("2027-01-11")) == pytest.approx(4)
    assert P.cost("gemini-4-carbon", w, at_ms=_ms("2027-01-12")) == pytest.approx(5)


def test_trace_calls_are_priced_at_their_own_time():
    from tokensplit import otel
    u = {"input_tokens": 1_000_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
         "output_tokens": 0}
    _, before, _ = otel._split("work", u, "gemini-3.6-flash", _ms("2026-12-20"))
    _, after, _ = otel._split("work", u, "gemini-3.6-flash", _ms("2027-02-01"))
    assert before["work"] == pytest.approx(0.75) and after["work"] == pytest.approx(1.5)


@pytest.mark.parametrize("changes, msg", [
    ("2027-01-01", "expected a list"),
    ([{"input": 1}], 'needs "from"'),
    ([{"from": "2027-01-01", "inputs": 1}], "'inputs' must be one of"),
    ([{"from": "2027-01-01", "input": -1}], "'input' must be one of"),
    ([{"from": "2027-01-01", "long_context": {"input": 9}}], "cannot hold long_context"),  # #90 QA
])
def test_bad_dated_changes_are_refused(tmp_path, changes, msg):
    rates = dict.fromkeys(P.RATE_KEYS, 1)
    with pytest.raises(P.PricesError, match=msg):
        P.load_prices(write(tmp_path, {"models": {"m": dict(rates, changes=changes)}}))
