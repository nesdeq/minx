"""The settings module's own rules: the cost one turn comes to by the price tables, and the narrow-value table's fields."""

import dataclasses
from types import SimpleNamespace

import pytest

from minx import settings
from minx.settings import LONG_CONTEXT_THRESHOLD


def _usage(input_tokens, output_tokens, cached=0, written=0):
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=cached, cache_write_tokens=written),
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )


def test_turn_cost_uses_the_long_context_tier_past_the_threshold():
    short = settings.turn_cost(_usage(LONG_CONTEXT_THRESHOLD, 1_000), "gpt-5.5")
    long = settings.turn_cost(_usage(LONG_CONTEXT_THRESHOLD + 1, 1_000), "gpt-5.5")
    assert short == pytest.approx(272_000 / 1e6 * 5.00 + 1_000 / 1e6 * 30.00)
    assert long == pytest.approx(272_001 / 1e6 * 10.00 + 1_000 / 1e6 * 45.00)
    # a model without a second tier bills one flat rate at any size
    assert settings.turn_cost(_usage(400_000, 0), "gpt-5.1") == pytest.approx(400_000 / 1e6 * 1.25)


def test_turn_cost_bills_cache_writes_at_the_write_rate():
    # gpt-5.6 is the first family that charges for writing the cache
    cost = settings.turn_cost(_usage(1_000, 100, cached=600, written=300), "gpt-5.6-luna")
    assert cost == pytest.approx(
        100 / 1e6 * 0.20 + 600 / 1e6 * 0.02 + 300 / 1e6 * 0.25 + 100 / 1e6 * 1.20
    )


def test_turn_cost_long_context_tier_carries_the_write_rate():
    tokens = LONG_CONTEXT_THRESHOLD + 1
    cost = settings.turn_cost(_usage(tokens, 0, written=1_000), "gpt-5.6-luna")
    assert cost == pytest.approx((tokens - 1_000) / 1e6 * 0.40 + 1_000 / 1e6 * 0.50)


def test_turn_cost_prices_writes_as_input_without_a_published_write_rate():
    # writing the cache is free before gpt-5.6, so the tokens bill as plain input
    cost = settings.turn_cost(_usage(1_000, 0, written=400), "gpt-5.1")
    assert cost == pytest.approx(1_000 / 1e6 * 1.25)


def test_turn_cost_clamps_cache_writes_to_the_uncached_remainder():
    cost = settings.turn_cost(_usage(1_000, 0, cached=900, written=500), "gpt-5.6-luna")
    assert cost == pytest.approx(900 / 1e6 * 0.02 + 100 / 1e6 * 0.25)


def test_turn_cost_never_goes_negative_on_a_bad_cached_count():
    # cached_tokens is a subset of input_tokens; a larger count would price the turn negative
    cost = settings.turn_cost(_usage(50, 0, cached=2_000_000), "gpt-5.1")
    assert cost == pytest.approx(50 / 1e6 * 0.125)


def test_turn_cost_is_unavailable_on_a_tier_the_price_tables_do_not_hold():
    usage = _usage(1_000, 100)
    standard = settings.turn_cost(usage, "gpt-5.1")
    assert standard is not None
    for tier in (None, "default", "auto"):
        assert settings.turn_cost(usage, "gpt-5.1", 0, tier) == pytest.approx(standard), tier
    for tier in ("flex", "priority"):
        assert settings.turn_cost(usage, "gpt-5.1", 0, tier) is None, tier


def test_the_tables_hold_one_set_of_models():
    # a model priced without its window would estimate costs and never arm auto-compact, and the other way round
    assert set(settings.PRICES) == set(settings.CONTEXT_WINDOWS)
    assert set(settings.LONG_CONTEXT_PRICES) <= set(settings.PRICES)


def test_the_gpt_6_1_and_6_2_models_are_priced_with_their_five_percent_cache_reads():
    for model, rate in (("gpt-6.1-sol", 2.00), ("gpt-6.1-terra", 1.00), ("gpt-6.2-astra", 8.00), ("gpt-6.2-sol", 2.00)):
        cost = settings.turn_cost(_usage(1_000_000, 0, cached=1_000_000), model)
        assert cost == pytest.approx(2 * rate * 0.05), model  # past the threshold, so the long-context tier
        assert settings.window_for(model) == 1_050_000


def test_every_narrow_field_is_a_setting():
    # the startup warning reads each field NARROW_VALUES names off the settings
    assert set(settings.NARROW_VALUES) <= {field.name for field in dataclasses.fields(settings.Settings)}
