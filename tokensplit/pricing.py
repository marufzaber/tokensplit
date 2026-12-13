# SPDX-License-Identifier: Apache-2.0
"""List API prices and per-call cost.

Prices live in prices.json next to this file (dated, with its source). A user file given with
`tokensplit report --prices FILE` has the same shape; its top-level fields and its models replace
the built-in ones (a model not in the user file keeps its built-in price).

A model's prices may have a `long_context` rate card: when a call's prompt (input + cache read +
cache write tokens) is above `above_prompt_tokens`, every rate of the call comes from that card.
Claude Code prices Claude Haiku 5.5 this way.

A model's prices may also have `changes`: [{"from": "YYYY-MM-DD", <rates that change>}], for a list
price the provider has announced for a date (base rates only, not the long-context card). A call on or after that date (UTC) uses the changed
rates; a call with no time uses the entry's own rates.

Model ids match an entry exactly, or by a prefix followed by a date or version suffix
(claude-opus-4-1-20250805, gpt-4.1-2025-04-14, claude-3-opus-latest), so a variant such as
gpt-4.1-nano never takes gpt-4.1's price.
"""
import json, os, re, sys
from datetime import datetime, timezone

RATE_KEYS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
DEFAULT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prices.json")


class PricesError(ValueError):
    """A prices file is missing, unreadable or malformed."""


def _check_rates(where, r):
    if not isinstance(r, dict):
        raise PricesError(f"{where}: expected an object with {', '.join(RATE_KEYS)}")
    for k in RATE_KEYS:
        v = r.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise PricesError(f"{where}: '{k}' must be a number >= 0 (USD per million tokens)")


def _check_changes(where, changes):
    if changes is None:
        return
    if not isinstance(changes, list):
        raise PricesError(f"{where}.changes: expected a list of {{\"from\": \"YYYY-MM-DD\", <rates>}}")
    for i, ch in enumerate(changes):
        w = f"{where}.changes[{i}]"
        if not isinstance(ch, dict) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(ch.get("from", ""))):
            raise PricesError(f"{w}: needs \"from\": \"YYYY-MM-DD\"")
        if "long_context" in ch:
            raise PricesError(f"{w}: a dated change cannot hold long_context; give the model a new entry instead")
        for k, v in ch.items():
            if k == "from":
                continue
            if k not in RATE_KEYS or isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise PricesError(f"{w}: '{k}' must be one of {', '.join(RATE_KEYS)} with a number >= 0")


def _check(table, path):
    if not isinstance(table, dict) or not isinstance(table.get("models", {}), dict):
        raise PricesError(f"{path}: expected an object with a 'models' object")
    for k in ("as_of", "source"):
        if table.get(k) is not None and not isinstance(table[k], str):
            raise PricesError(f"{path}: '{k}' must be a string")
    w = table.get("web_search_per_1k")
    if w is not None and (isinstance(w, bool) or not isinstance(w, (int, float)) or w < 0):
        raise PricesError(f"{path}: 'web_search_per_1k' must be a number >= 0 (USD per 1,000 searches)")
    for name, r in table.get("models", {}).items():
        _check_rates(f"{path}: models.{name}", r)
        _check_changes(f"{path}: models.{name}", r.get("changes"))
        lc = r.get("long_context")
        if lc is not None:
            _check_rates(f"{path}: models.{name}.long_context", lc)
            t = lc.get("above_prompt_tokens")
            if isinstance(t, bool) or not isinstance(t, int) or t <= 0:
                raise PricesError(f"{path}: models.{name}.long_context.above_prompt_tokens must be a whole number > 0")


def _read(path):
    try:
        with open(path) as fh:
            table = json.load(fh)
    except OSError as e:
        raise PricesError(f"{path}: {e.strerror or e}")
    except ValueError as e:
        raise PricesError(f"{path}: not valid JSON ({e})")
    _check(table, path)
    return table


def load_prices(path=None):
    """The built-in table, with the user file at `path` (if any) laid over it."""
    table = _read(DEFAULT_FILE)
    table["file"] = "built-in"
    table["overridden_models"] = []
    if path:
        user = _read(path)
        user.setdefault("as_of", None)    # the built-in date and source do not describe the user's prices
        user.setdefault("source", None)
        models = dict(table["models"])
        models.update(user.get("models", {}))
        for k, v in user.items():
            if k != "models":
                table[k] = v
        table["models"] = models
        table["file"] = os.path.basename(path)
        table["overridden_models"] = sorted(user.get("models", {}))
        as_of = user.get("as_of")
        if isinstance(as_of, str) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of):
            print(f"tokensplit: warning: {table['file']}: as_of {as_of!r} is not a date (YYYY-MM-DD); "
                  "the report shows it as given", file=sys.stderr)
    return table


def price_words(p):
    """How the summary and the HTML header name the prices (from a report's "prices" block)."""
    if not p or p.get("file") in (None, "built-in"):
        return "list API prices"
    return f"list API prices and {p['file']}"


_active = load_prices()
BUILTIN = load_prices()  # Claude Code's own prices, whatever --prices says (for its cost records)


def set_prices(table):
    """Use `table` (from load_prices) for every cost computed from now on."""
    global _active
    _active = table


def active_prices():
    return _active


def basis():
    """What the report says about its prices."""
    t = _active
    return {"as_of": t.get("as_of"), "source": t.get("source"), "file": t.get("file"),
            "overridden_models": list(t.get("overridden_models", []))}


# What may follow an entry's id: a date (-20250805, -2025-04-14), a 3+ digit version (-001), -latest or
# @version. One digit is not enough: claude-sonnet-5-5 is not a version of claude-sonnet-5.
_SNAPSHOT = re.compile(r"(-\d{3}|-latest\b|@)")
_CONTEXT_TAG = re.compile(r"\[[^\]]*\]$")  # Claude Code's context-window tag, as in claude-opus-4-6[1m]
_ROUTE_PREFIX = re.compile(r"^(models|openai|google|gemini|anthropic)/")  # Gemini SDKs, LiteLLM-style routing


def model_prices(model, table=None):
    """Prices for a model id: an exact entry, else the longest entry followed by a date or version
    suffix (claude-opus-5-5-20261201, gpt-4.1-2025-04-14). A leading "models/", "openai/", "google/",
    "gemini/" or "anthropic/" (Gemini SDKs, LiteLLM-style routing) and a trailing "[1m]"-style tag
    (Claude Code) are ignored. None when unknown."""
    if not model:
        return None
    models = (table or _active)["models"]
    model = _CONTEXT_TAG.sub("", _ROUTE_PREFIX.sub("", model))
    if model in models:
        return models[model]
    best = max((k for k in models if model.startswith(k) and _SNAPSHOT.match(model, len(k))), key=len, default=None)
    return models[best] if best else None


def _on(p, at_ms):
    """The entry's rates on the day of `at_ms` (epoch ms, UTC), after any dated changes."""
    changes = p.get("changes")
    if not changes or at_ms is None:
        return p
    day = datetime.fromtimestamp(at_ms / 1000, timezone.utc).strftime("%Y-%m-%d")
    out = dict(p)
    for ch in sorted(changes, key=lambda c: c["from"]):
        if ch["from"] <= day:
            out.update({k: v for k, v in ch.items() if k in RATE_KEYS})
    return out


def _rates(model, u, table=None, at_ms=None):
    p = model_prices(model, table)
    if p is None:
        return None
    p = _on(p, at_ms)
    lc = p.get("long_context")
    if lc:
        prompt = sum((u.get(k, 0) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        if prompt > lc["above_prompt_tokens"]:
            return lc
    return p


def cost_parts(model, u, table=None, at_ms=None):
    """(input-side cost, output cost) in USD for one call's usage, or None for an unknown model.
    `table` defaults to the active prices; `at_ms` (the call's time) selects dated price changes."""
    r = _rates(model, u, table, at_ms)
    if r is None:
        return None
    cc = u.get("cache_creation") or {}
    w5 = cc.get("ephemeral_5m_input_tokens", 0) or 0
    w1 = cc.get("ephemeral_1h_input_tokens", 0) or 0
    if not (w5 or w1):
        w5 = u.get("cache_creation_input_tokens", 0) or 0
    inp = ((u.get("input_tokens", 0) or 0) * r["input"] + (u.get("cache_read_input_tokens", 0) or 0) * r["cache_read"]
           + w5 * r["cache_write_5m"] + w1 * r["cache_write_1h"]) / 1e6
    out = (u.get("output_tokens", 0) or 0) * r["output"] / 1e6
    return inp, out


def cost(model, u, table=None, at_ms=None):
    """USD for one call's usage, or None for an unknown model."""
    parts = cost_parts(model, u, table, at_ms)
    return None if parts is None else parts[0] + parts[1]


PRICES_HINT = "`tokensplit prices MODEL > my-prices.json` writes a file to fill in; then add --prices my-prices.json"


def template(models=()):
    """A prices file to fill in (#69): the listed models, with their built-in rates when the table
    knows them and every rate at 0 otherwise; or, with no models, the built-in table to edit.
    Same shape as --prices FILE takes."""
    builtin = load_prices()
    if not models:
        return {"as_of": builtin["as_of"], "source": builtin["source"], "unit": "USD per million tokens",
                "models": builtin["models"]}
    known = {m: model_prices(m, builtin) for m in models}
    out = {m: dict(p) if p else dict.fromkeys(RATE_KEYS, 0) for m, p in known.items()}
    if all(known.values()):
        return {"as_of": builtin["as_of"], "source": builtin["source"], "unit": "USD per million tokens",
                "models": out}
    return {"as_of": "YYYY-MM-DD", "source": "where these prices come from",
            "unit": "USD per million tokens", "models": out}


def price_by_prefix(model):
    """Base rates as a tuple (input, output, cache read, cache write 5m, cache write 1h), or None."""
    p = model_prices(model)
    return tuple(p[k] for k in RATE_KEYS) if p else None


# Built-in base rates as tuples, keyed by model (read-only view for callers and tests).
PRICES = {m: tuple(r[k] for k in RATE_KEYS) for m, r in _active["models"].items()}
