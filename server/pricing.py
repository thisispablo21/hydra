"""Model rate table for pricing usage_messages rows.

Rates:
- https://platform.claude.com/docs/en/about-claude/pricing
- https://developers.openai.com/api/docs/pricing
- https://aistudio.google.com/docs/pricing (was ai.google.dev/gemini-api/docs/pricing)

Cost is computed HERE, at query time, and never stored on the row - so
correcting a rate retroactively fixes every historical figure the dashboard
shows. `usage_messages` holds only token counts.

An unrecognised model returns None, never 0.0. A silent $0 for a model we
haven't listed is the one failure that would make the whole dashboard quietly
wrong, so unpriced rows are counted and surfaced instead.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import NamedTuple


class LongPrompt(NamedTuple):
    """Surcharge on a whole request whose prompt exceeds `threshold` tokens.

    The prompt counts uncached input, cache reads and cache writes.
    `input_mult` scales input and both cache kinds; `output_mult` scales output.
    """

    threshold: int
    input_mult: float
    output_mult: float


class Rate(NamedTuple):
    input: float
    output: float
    cache_read_mult: float = 0.1
    fast_mult: float = 2.0
    long_prompt: LongPrompt | None = None


# OpenAI model pages, fetched 2026-12-04: "more than 272K input tokens are priced
# at 2x input and cache rates and 1.5x output for the full request".
_GPT_LONG = LongPrompt(272_000, 2.0, 1.5)
# Anthropic pricing page, fetched 2026-12-04: Haiku 5.5 is $0.10/$0.50 "for prompts
# up to 100,000 tokens" and $0.50/$2.50 over, counting cache reads and writes.
_HAIKU_5_5_LONG = LongPrompt(100_000, 5.0, 5.0)

# USD per million tokens.
# Only rates we can actually cite live here; anything else is deliberately
# unpriced rather than guessed. Claude models other than Haiku 5.5 serve their
# 1M context at these standard rates, so the `[1m]` suffix needs no dimension of
# its own. Prompt-length surcharges are per request (`Rate.long_prompt`); the
# usage summary groups rows by `prompt_over` so summed groups stay priceable.
# Measured 2026-12-04: 1,307 gpt-6.2-sol rows cross 272k.
RATES: dict[str, Rate] = {
    "claude-fable-5-2": Rate(8.0, 40.0, 0.025),
    "claude-mythos-5-2": Rate(8.0, 40.0, 0.025),
    "claude-fable-5-1": Rate(10.0, 50.0, 0.025),
    "claude-mythos-5-1": Rate(10.0, 50.0, 0.025),
    "claude-fable-5": Rate(10.0, 50.0),
    "claude-mythos-5": Rate(10.0, 50.0),
    # Opus 5.6 and Sonnet 5.6: Anthropic pricing page, fetched 2026-12-27.
    "claude-opus-5-6": Rate(4.0, 20.0, 0.05),
    "claude-opus-5-5": Rate(4.0, 20.0, 0.05),
    "claude-opus-5": Rate(5.0, 25.0),
    "claude-opus-4-8": Rate(5.0, 25.0),
    "claude-opus-4-7": Rate(5.0, 25.0),
    "claude-opus-4-6": Rate(5.0, 25.0),
    "claude-opus-4-5": Rate(5.0, 25.0),
    "claude-sonnet-5-6": Rate(2.0, 10.0, 0.05),
    "claude-sonnet-5-5": Rate(2.0, 10.0, 0.05),
    "claude-sonnet-5": Rate(2.0, 10.0),
    "claude-sonnet-4-6": Rate(3.0, 15.0),
    "claude-sonnet-4-5": Rate(3.0, 15.0),
    "claude-haiku-5-5": Rate(0.10, 0.50, long_prompt=_HAIKU_5_5_LONG),
    "claude-haiku-4-5": Rate(1.0, 5.0),
    # https://developers.openai.com/api/docs/pricing, fetched 2026-12-04. Terra's
    # standard row is not listed: its Flex row ($0.50/$2.50) is "50% lower than
    # Standard", and its page gives a $1.25 30m write = 1.25x a $1.00 input.
    # Luna likewise: Flex $0.05/$0.25 at 50% of Standard; its page gives 10% cached input.
    # 6.3-astra: same page, fetched 2026-12-27.
    "gpt-6.3-astra": Rate(8.0, 40.0, 0.05, long_prompt=_GPT_LONG),
    "gpt-6.2-astra": Rate(8.0, 40.0, 0.05, long_prompt=_GPT_LONG),
    "gpt-6.2-sol": Rate(2.0, 10.0, 0.05, long_prompt=_GPT_LONG),
    "gpt-6.1-terra": Rate(1.0, 5.0, 0.05, long_prompt=_GPT_LONG),
    "gpt-6-luna": Rate(0.10, 0.50, 0.1, long_prompt=_GPT_LONG),
    "gpt-6-astra": Rate(10.0, 50.0, long_prompt=_GPT_LONG),
    "gpt-6.1-sol": Rate(2.0, 10.0, 0.05, long_prompt=_GPT_LONG),
    # gpt-5.6-sol's promotion ended, so it lives in DATED_RATES below.
    "gpt-5.6-terra": Rate(2.0, 12.0, long_prompt=_GPT_LONG),
    "gpt-5.6-luna": Rate(0.2, 1.2, long_prompt=_GPT_LONG),
    "gpt-5.5": Rate(5.0, 30.0, fast_mult=2.5, long_prompt=_GPT_LONG),
    # Gemini API Standard paid tier, fetched 2026-11-24; output includes thinking
    # tokens, caching is implicit-only (no storage charge), no context tiering.
    # agy reports it as gemini-4-neon-<effort>; Google does not price by effort.
    # Dated Gemini rates live in DATED_RATES below.
    # agy's claude-<model>-<effort> ids price at the Anthropic rows above. The
    # Google page lists no Claude rate, so Anthropic list price is a stand-in,
    # not a confirmed agy bill.
    "gemini-4-neon": Rate(3.0, 15.0, 0.05),
    # Same page and fetch: Hydrogen "$1.50" input, "$7.50" output, "$0.075"
    # cached input, undated; agy reports gemini-4-hydrogen-<effort>.
    "gemini-4-hydrogen": Rate(1.5, 7.5, 0.05),
}

# Rates that change on a date: (first day in force, Rate), ascending, the first
# with no lower bound. A row is priced at the rate on the UTC date of its ts -
# the page gives no timezone. Gemini API Standard paid tier, fetched 2026-11-24:
# carbon/argon "$2.00 through November 30, 2026" / "$4.00 starting December 1,
# 2026" (output $10/$20, cache $0.10/$0.20); 3.8-flash "$0.75 through December
# 31, 2026" / "$1.50 starting January 1, 2027" (output $3.75/$7.50, cache
# $0.075/$0.15). 3.8-flash cache storage ($0.50 then $1.00 per 1M tokens per
# hour) stays unpriced: rows carry no storage duration.
# gpt-5.6-sol: OpenAI's page, fetched 2026-12-27, lists $5/$30 with no switch day.
# The day is second-hand: a forum post quotes OpenAI's email as normal pricing
# "starting November 30"; an article quotes the page as promo "until November 30".
DATED_RATES: dict[str, tuple[tuple[str, Rate], ...]] = {
    "gemini-4-carbon": (
        ("", Rate(2.0, 10.0, 0.05)),
        ("2026-12-01", Rate(4.0, 20.0, 0.05)),
    ),
    "gemini-4-argon": (
        ("", Rate(2.0, 10.0, 0.05)),
        ("2026-12-01", Rate(4.0, 20.0, 0.05)),
    ),
    "gemini-3.8-flash": (
        ("", Rate(0.75, 3.75)),
        ("2027-01-01", Rate(1.5, 7.5)),
    ),
    "gpt-5.6-sol": (
        ("", Rate(4.0, 20.0, long_prompt=_GPT_LONG)),
        ("2026-11-30", Rate(5.0, 30.0, long_prompt=_GPT_LONG)),
    ),
}

# Deliberately unpriced aliases, matched after `normalize_model`. Guardian
# reviews report codex-auto-review, a hidden routing alias OpenAI never maps to a
# public model. agy briefly reported gemini-4-hydrogen-tiered-<effort>, which
# Google's pricing page does not list. Tokens still count; the dashboard notes
# them instead of flagging them as a missing rate.
KNOWN_UNPRICED = frozenset({"codex-auto-review", "gemini-4-hydrogen-tiered"})

# Every distinct long-prompt threshold, ascending, for the summary's grouping.
_ALL_RATES = [*RATES.values(), *(rate for sched in DATED_RATES.values() for _, rate in sched)]
PROMPT_THRESHOLDS: tuple[int, ...] = tuple(
    sorted({r.long_prompt.threshold for r in _ALL_RATES if r.long_prompt is not None})
)

# Anthropic's; OpenAI's 30m write is also 1.25x, and Codex writes land in 5m.
CACHE_WRITE_5M_MULT = 1.25
CACHE_WRITE_1H_MULT = 2.0

# Service tier scales the whole bill, every column by the same factor - fast
# mode is 2x base on input, cached input, cache writes and output for every gpt
# model except gpt-5.5 (2.5x, via Rate.fast_mult), and flex/batch exactly 0.5x.
# So this is a multiplier over the computed cost rather than a second rate table
# keyed on (model, tier).
# OpenAI renamed "priority" to "fast" on 2026-07-30 and accepts both.
# Absent (NULL) means default: Codex only writes a tier when a thread applies
# settings, and no tier recorded means nothing moved it off the standard rate.
# An unrecognised tier is unpriced rather than assumed 1x - silently charging
# base for a premium tier is the same failure mode as a $0 unknown model.
_FAST_TIERS = frozenset({"priority", "fast"})
TIER_MULT: dict[str, float] = {
    "default": 1.0,
    "standard": 1.0,
    "auto": 1.0,
    "priority": 2.0,
    "fast": 2.0,
    "flex": 0.5,
    "batch": 0.5,
}

# Server-side web search is billed per request, not per token.
WEB_SEARCH_USD_PER_1K = 10.0

_SUFFIX_RE = re.compile(r"\[[^\]]*\]$")
_DATED_RE = re.compile(r"-\d{8}$")
_AGY_EFFORT_RE = re.compile(r"^((?:gemini|claude)-.+)-(?:low|medium|high|xhigh|max)$")


def normalize_model(model: str) -> str:
    """Reduce a transcript model id to a rate-table key.

    Handles the two shapes Claude Code actually writes: a bare alias
    ("claude-opus-5"), and a dated full id ("claude-haiku-4-5-20251001").
    Also strips a trailing "[1m]"-style routing suffix, which the transcript
    drops but other sources (the statusline payload) carry, and agy's trailing
    effort ("gemini-4-neon-high", "claude-opus-5-5-high").
    """
    key = _SUFFIX_RE.sub("", (model or "").strip()).lower()
    if key in RATES or key in DATED_RATES:
        return key
    effort = _AGY_EFFORT_RE.fullmatch(key)
    if effort:
        return effort.group(1)
    return _DATED_RE.sub("", key)


def _utc_day(at: str | None) -> str | None:
    """UTC calendar date of an ISO date or timestamp; a naive stamp is UTC."""
    text = (at or "").strip()
    try:
        if len(text) == 10:
            return date.fromisoformat(text).isoformat()
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC)
    return moment.date().isoformat()


def rate_for(model: str, at: str | None = None) -> Rate | None:
    """Rate in force for `model` at `at`, an ISO date or timestamp.

    A dated model with no `at` is unpriced: guessing the period would misprice
    every row on the other side of the switch.
    """
    key = normalize_model(model)
    schedule = DATED_RATES.get(key)
    if schedule is None:
        return RATES.get(key)
    day = _utc_day(at)
    if day is None:
        return None
    found: Rate | None = None
    for start, rate in schedule:
        if day >= start:
            found = rate
    return found


def tier_mult(service_tier: str | None) -> float | None:
    """Cost multiplier for a service tier. None means the tier is unpriced."""
    if service_tier is None or not service_tier.strip():
        return 1.0
    return TIER_MULT.get(service_tier.strip().lower())


def cost_components(
    model: str,
    *,
    at: str | None = None,
    service_tier: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_5m_tokens: int = 0,
    cache_write_1h_tokens: int = 0,
    web_search_requests: int = 0,
    prompt_over: int = 0,
) -> dict[str, float] | None:
    """Per-component cost for one row or pre-summed group. None if unknown model.

    `prompt_over` is the largest `PROMPT_THRESHOLDS` entry every request in the
    group exceeds (0 for none); a model's surcharge applies at or above its own.

    Split out because "where does the money actually go" is not answerable from
    token counts: cache reads dominate token volume but bill at 0.1x, so the
    shape of the cost is nothing like the shape of the tokens.
    """
    rate = rate_for(model, at)
    if rate is None:
        return None
    mult = tier_mult(service_tier)
    if mult is None:
        return None
    if (service_tier or "").strip().lower() in _FAST_TIERS:
        mult = rate.fast_mult
    in_mult = out_mult = mult
    long = rate.long_prompt
    if long is not None and prompt_over >= long.threshold:
        in_mult, out_mult = mult * long.input_mult, mult * long.output_mult
    return {
        "input": input_tokens * rate.input * in_mult / 1_000_000,
        "output": output_tokens * rate.output * out_mult / 1_000_000,
        "cache_read": (
            cache_read_tokens * rate.input * rate.cache_read_mult * in_mult / 1_000_000
        ),
        "cache_write_5m": (
            cache_write_5m_tokens * rate.input * CACHE_WRITE_5M_MULT * in_mult / 1_000_000
        ),
        "cache_write_1h": (
            cache_write_1h_tokens * rate.input * CACHE_WRITE_1H_MULT * in_mult / 1_000_000
        ),
        "web_search": web_search_requests * WEB_SEARCH_USD_PER_1K * mult / 1000,
    }


def cost_usd(
    model: str, *, at: str | None = None, service_tier: str | None = None, **counters: int
) -> float | None:
    """Price one row (or one pre-summed group). None if model or tier is unknown."""
    parts = cost_components(model, at=at, service_tier=service_tier, **counters)
    return None if parts is None else sum(parts.values())
