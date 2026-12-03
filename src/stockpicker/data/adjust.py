"""Adjusting raw bars on read, for the splits and dividends known at the time.

The store keeps prices as they traded. Reading as of T, a bar is put on the
share basis of T: divided by every split after it, its volume multiplied by
them. A total-return read also scales a bar for every dividend after it, by
one minus the dividend over the close before its ex-date, so returns across
the ex-date include the payout. Splits and dividends after T are never applied:
the caller passes only what was known as of T.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from stockpicker.core.types import Bar
from stockpicker.data.source import ActionKind, CorporateAction


class Adjustment(StrEnum):
    """How a read adjusts raw bars."""

    RAW = "raw"
    """As traded."""
    SPLITS = "splits"
    """On the share basis of the as-of time: comparable prices and volumes."""
    TOTAL = "total"
    """Split-adjusted and dividend-adjusted: comparable total returns."""


def adjust(
    bars: Sequence[Bar], actions: Sequence[CorporateAction], adjustment: Adjustment
) -> list[Bar]:
    """The bars, in event-time order, adjusted for the actions; the inputs are not changed."""
    ordered = sorted(bars, key=lambda bar: bar.event_time)
    if adjustment is Adjustment.RAW:
        return ordered
    scales = (
        _dividend_scales(ordered, [a for a in actions if a.kind is ActionKind.DIVIDEND])
        if adjustment is Adjustment.TOTAL
        else []
    )
    adjusted: list[Bar] = []
    for bar in ordered:
        ratio = split_ratio(bar, actions)
        scale = _product(f for when, f in scales if when > bar.event_time)
        adjusted.append(_scaled(bar, scale / ratio, ratio))
    return adjusted


def split_ratio(bar: Bar, actions: Sequence[CorporateAction]) -> Decimal:
    """How many shares now for each share when the bar closed."""
    return _product(
        a.value for a in actions if a.kind is ActionKind.SPLIT and a.event_time > bar.event_time
    )


def _dividend_scales(
    ordered: list[Bar], dividends: list[CorporateAction]
) -> list[tuple[datetime, Decimal]]:
    """Each dividend's ex-time and the factor it applies to earlier bars.

    A dividend with no bar before it, or one at least as large as that bar's close,
    cannot be scaled for and is left out.
    """
    scales: list[tuple[datetime, Decimal]] = []
    for dividend in dividends:
        before = [bar for bar in ordered if bar.event_time < dividend.event_time]
        if before and dividend.value < before[-1].close:
            scales.append((dividend.event_time, 1 - dividend.value / before[-1].close))
    return scales


def _product(values: Iterable[Decimal]) -> Decimal:
    product = Decimal(1)
    for value in values:
        product *= value
    return product


def _scaled(bar: Bar, price: Decimal, volume: Decimal) -> Bar:
    if price == 1 and volume == 1:
        return bar
    return replace(
        bar,
        open=bar.open * price,
        high=bar.high * price,
        low=bar.low * price,
        close=bar.close * price,
        volume=int((bar.volume * volume).to_integral_value()),
    )
