"""Per-model usage pricing."""

import pytest

from server import pricing


def test_fable_5_1_cache_reads_use_reduced_multiplier():
    parts = pricing.cost_components("claude-fable-5-1", cache_read_tokens=1_000_000)

    assert parts is not None
    assert parts["cache_read"] == pytest.approx(0.25)


@pytest.mark.parametrize("model", ["claude-fable-5-2", "claude-mythos-5-2"])
def test_fable_5_2_rates_and_reduced_cache_reads(model):
    parts = pricing.cost_components(
        model,
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_5m_tokens=1_000_000,
        cache_write_1h_tokens=1_000_000,
    )

    assert parts is not None
    assert parts["input"] == pytest.approx(8.0)
    assert parts["output"] == pytest.approx(40.0)
    assert parts["cache_read"] == pytest.approx(0.20)
    assert parts["cache_write_5m"] == pytest.approx(10.0)
    assert parts["cache_write_1h"] == pytest.approx(16.0)


def test_opus_5_5_rates_and_reduced_cache_reads():
    parts = pricing.cost_components(
        "claude-opus-5-5",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_5m_tokens=1_000_000,
        cache_write_1h_tokens=1_000_000,
    )

    assert parts is not None
    assert parts["input"] == pytest.approx(4.0)
    assert parts["output"] == pytest.approx(20.0)
    assert parts["cache_read"] == pytest.approx(0.20)
    assert parts["cache_write_5m"] == pytest.approx(5.0)
    assert parts["cache_write_1h"] == pytest.approx(8.0)


def test_sonnet_5_5_rates_and_reduced_cache_reads():
    parts = pricing.cost_components(
        "claude-sonnet-5-5",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_5m_tokens=1_000_000,
        cache_write_1h_tokens=1_000_000,
    )

    assert parts is not None
    assert parts["input"] == pytest.approx(2.0)
    assert parts["output"] == pytest.approx(10.0)
    assert parts["cache_read"] == pytest.approx(0.10)
    assert parts["cache_write_5m"] == pytest.approx(2.5)
    assert parts["cache_write_1h"] == pytest.approx(4.0)


def test_sonnet_5_uses_permanent_rates():
    parts = pricing.cost_components(
        "claude-sonnet-5", input_tokens=1_000_000, output_tokens=1_000_000
    )

    assert parts is not None
    assert parts["input"] == pytest.approx(2.0)
    assert parts["output"] == pytest.approx(10.0)


def test_gpt_6_1_sol_rates_and_fast_tier():
    base = dict(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000)
    std = pricing.cost_components("gpt-6.1-sol", at=None, service_tier="default", **base)
    fast = pricing.cost_components("gpt-6.1-sol", at=None, service_tier="priority", **base)

    assert std is not None and fast is not None
    assert (std["input"], std["cache_read"], std["output"]) == pytest.approx((2.0, 0.1, 10.0))
    assert (fast["input"], fast["cache_read"], fast["output"]) == pytest.approx((4.0, 0.2, 20.0))


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        ("2026-11-29T23:59:59Z", (4.0, 0.4, 20.0)),
        ("2026-11-30T00:00:00Z", (5.0, 0.5, 30.0)),
    ],
)
def test_gpt_5_6_sol_promo_ends_november_30(at, expected):
    parts = pricing.cost_components(
        "gpt-5.6-sol",
        at=at,
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
    )

    assert parts is not None
    assert (parts["input"], parts["cache_read"], parts["output"]) == pytest.approx(expected)


def test_unknown_model_stays_unpriced():
    assert pricing.rate_for("model-from-the-future") is None
    assert pricing.cost_components("model-from-the-future") is None


@pytest.mark.parametrize(
    ("agy_id", "key"),
    [
        ("claude-opus-5-5-high", "claude-opus-5-5"),
        ("claude-opus-5-5-low", "claude-opus-5-5"),
        ("claude-sonnet-5-5-medium", "claude-sonnet-5-5"),
        ("gemini-4-carbon-high", "gemini-4-carbon"),
        ("gemini-3.8-flash-low", "gemini-3.8-flash"),
    ],
)
def test_agy_effort_suffix_normalises_to_the_rate_key(agy_id, key):
    assert pricing.normalize_model(agy_id) == key


def test_agy_claude_id_gets_the_anthropic_rate():
    assert pricing.rate_for("claude-opus-5-5-high") == pricing.RATES["claude-opus-5-5"]
    assert pricing.rate_for("claude-sonnet-5-5-low") == pricing.RATES["claude-sonnet-5-5"]


@pytest.mark.parametrize(
    ("model", "last_old", "first_new", "old_in", "new_in"),
    [
        ("gemini-4-carbon", "2026-11-30T23:59:59Z", "2026-12-01T00:00:00Z", 2.0, 4.0),
        ("gemini-4-argon", "2026-11-30T23:59:59Z", "2026-12-01T00:00:00Z", 2.0, 4.0),
        ("gemini-3.8-flash", "2026-12-31T23:59:59Z", "2027-01-01T00:00:00Z", 0.75, 1.5),
    ],
)
def test_dated_rate_switches_on_its_date(model, last_old, first_new, old_in, new_in):
    old_rate = pricing.rate_for(model, last_old)
    new_rate = pricing.rate_for(model, first_new)
    assert old_rate is not None and new_rate is not None
    assert (old_rate.input, new_rate.input) == (old_in, new_in)
    assert new_rate.output == 2 * old_rate.output
    assert pricing.cost_usd(model, at="2026-01-01", input_tokens=1_000_000) == old_in


@pytest.mark.parametrize(
    ("at", "day"),
    [
        ("2026-11-30T19:30:00-05:00", "2026-12-01"),
        ("2026-12-01T01:00:00+02:00", "2026-11-30"),
        ("2026-11-30T23:59:59.999999Z", "2026-11-30"),
        ("2026-11-30T23:59:59", "2026-11-30"),
        ("2026-11-30", "2026-11-30"),
        ("garbage", None),
        ("2026-13-99", None),
    ],
)
def test_utc_day_normalises_offsets(at, day):
    assert pricing._utc_day(at) == day


def test_dated_rate_without_a_timestamp_is_unpriced():
    assert pricing.rate_for("gemini-4-carbon") is None
    assert pricing.cost_components("gemini-3.8-flash-low", input_tokens=1) is None


def test_model_suffix_normalisation_is_unchanged():
    assert pricing.rate_for("claude-fable-5-1[1m]") == pricing.RATES["claude-fable-5-1"]
    assert pricing.rate_for("claude-haiku-4-5-20251001") == pricing.RATES["claude-haiku-4-5"]


def test_astra_prices_at_short_context_rates():
    parts = pricing.cost_components(
        "gpt-6-astra",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
    )

    assert parts is not None
    assert parts["input"] == pytest.approx(10.0)
    assert parts["output"] == pytest.approx(50.0)
    assert parts["cache_read"] == pytest.approx(1.0)


def test_fast_mode_doubles_every_component():
    base = dict(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_5m_tokens=1_000_000,
    )
    std = pricing.cost_components("gpt-6-astra", at=None, service_tier="default", **base)
    fast = pricing.cost_components("gpt-6-astra", at=None, service_tier="priority", **base)

    assert std is not None and fast is not None
    for part, value in std.items():
        assert fast[part] == pytest.approx(value * 2)


@pytest.mark.parametrize("tier", ["priority", "fast"])
def test_gpt_5_5_fast_tier_is_2_5x(tier: str):
    std = pricing.cost_components(
        "gpt-5.5", input_tokens=1_000_000, output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
    )
    fast = pricing.cost_components(
        "gpt-5.5", service_tier=tier, input_tokens=1_000_000,
        output_tokens=1_000_000, cache_read_tokens=1_000_000,
    )
    flex = pricing.cost_components("gpt-5.5", service_tier="flex", output_tokens=1_000_000)

    assert std is not None and fast is not None and flex is not None
    assert (std["input"], std["cache_read"], std["output"]) == pytest.approx((5.0, 0.5, 30.0))
    assert (fast["input"], fast["cache_read"], fast["output"]) == pytest.approx((12.5, 1.25, 75.0))
    assert flex["output"] == pytest.approx(15.0)


def test_codex_auto_review_alias_is_unpriced():
    assert pricing.cost_usd("codex-auto-review", input_tokens=1_000_000) is None


def test_priority_and_fast_are_the_same_tier():
    # OpenAI renamed priority -> fast on 2026-07-30 and accepts both spellings.
    assert pricing.tier_mult("priority") == pricing.tier_mult("fast") == 2.0


def test_absent_tier_prices_as_default():
    # Codex only records a tier when a thread applies settings; no record means
    # nothing moved the thread off the standard rate.
    assert pricing.tier_mult(None) == 1.0
    assert pricing.tier_mult("") == 1.0
    assert pricing.tier_mult("default") == 1.0
    assert pricing.tier_mult("standard") == 1.0


def test_unknown_tier_is_unpriced_not_assumed_base():
    assert pricing.tier_mult("scale") is None
    assert pricing.cost_components(
        "gpt-6-astra", service_tier="scale", input_tokens=1_000_000
    ) is None


def test_tier_is_case_and_space_insensitive():
    assert pricing.tier_mult(" Priority ") == 2.0


@pytest.mark.parametrize(
    ("model", "inp", "out", "cached"),
    [
        ("gpt-6.2-sol", 2.0, 10.0, 0.10),
        ("gpt-6.2-astra", 8.0, 40.0, 0.40),
        ("gpt-6.3-astra", 8.0, 40.0, 0.40),
        ("claude-opus-5-6", 4.0, 20.0, 0.20),
        ("claude-sonnet-5-6", 2.0, 10.0, 0.10),
        ("gpt-6.1-terra", 1.0, 5.0, 0.05),
        ("gpt-6-luna", 0.10, 0.50, 0.01),
        ("claude-haiku-5-5", 0.10, 0.50, 0.01),
    ],
)
def test_new_short_prompt_rates(model, inp, out, cached):
    parts = pricing.cost_components(
        model, input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000
    )

    assert parts is not None
    assert parts["input"] == pytest.approx(inp)
    assert parts["output"] == pytest.approx(out)
    assert parts["cache_read"] == pytest.approx(cached)


def test_gpt_long_prompt_doubles_input_and_cache_and_1_5x_output():
    base: dict[str, int] = dict(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_5m_tokens=1_000_000,
    )
    short = pricing.cost_components(
        "gpt-6.2-sol", at=None, service_tier=None, prompt_over=100_000, **base
    )
    long = pricing.cost_components(
        "gpt-6.2-sol", at=None, service_tier=None, prompt_over=272_000, **base
    )

    assert short is not None and long is not None
    assert long["input"] == pytest.approx(short["input"] * 2)
    assert long["cache_read"] == pytest.approx(short["cache_read"] * 2)
    assert long["cache_write_5m"] == pytest.approx(short["cache_write_5m"] * 2)
    assert long["output"] == pytest.approx(short["output"] * 1.5)


def test_haiku_5_5_long_prompt_matches_the_listed_over_100k_column():
    parts = pricing.cost_components(
        "claude-haiku-5-5",
        prompt_over=100_000,
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_5m_tokens=1_000_000,
        cache_write_1h_tokens=1_000_000,
    )

    assert parts is not None
    assert parts["input"] == pytest.approx(0.50)
    assert parts["output"] == pytest.approx(2.50)
    assert parts["cache_read"] == pytest.approx(0.05)
    assert parts["cache_write_5m"] == pytest.approx(0.625)
    assert parts["cache_write_1h"] == pytest.approx(1.0)


def test_long_prompt_composes_with_fast_tier():
    parts = pricing.cost_components(
        "gpt-6.2-sol", service_tier="fast", prompt_over=272_000, output_tokens=1_000_000
    )

    assert parts is not None
    assert parts["output"] == pytest.approx(10.0 * 2 * 1.5)


def test_prompt_thresholds_cover_every_surcharge():
    assert pricing.PROMPT_THRESHOLDS == (100_000, 272_000)
