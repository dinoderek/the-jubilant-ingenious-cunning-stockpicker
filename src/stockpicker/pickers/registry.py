"""Picker kinds: one registry, filled by the kinds themselves.

A kind is a factory that builds a `Picker` from a `PickerSetup`, registered
under its name with `@register("<kind>")`. Every module of the
`stockpicker.pickers` package is imported before the registry is read, so a
new kind is a new module here and needs no edit anywhere else; a kind defined
elsewhere, such as in a test, registers when its module is imported. An
experiment names kinds in its config (`stockpicker.core.config`).
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable
from typing import TypeVar

import stockpicker.pickers
from stockpicker.core.config import PICKER_KIND
from stockpicker.pickers.interface import Picker, PickerSetup

Factory = Callable[[PickerSetup], Picker]
F = TypeVar("F", bound=Factory)

_KINDS: dict[str, Factory] = {}


def register(kind: str) -> Callable[[F], F]:
    """Registers a factory under a kind name; a name taken twice is a ValueError."""
    if not PICKER_KIND.fullmatch(kind):
        raise ValueError(f"a picker kind is lower-case letters, digits and -, got {kind!r}")

    def add(factory: F) -> F:
        if kind in _KINDS:
            raise ValueError(f"picker kind {kind!r} is registered twice")
        _KINDS[kind] = factory
        return factory

    return add


def picker_kinds() -> dict[str, Factory]:
    """Every registered kind, by name, after importing every module of this package."""
    for module in pkgutil.iter_modules(stockpicker.pickers.__path__, "stockpicker.pickers."):
        importlib.import_module(module.name)
    return dict(sorted(_KINDS.items()))


def build_picker(setup: PickerSetup) -> Picker:
    """The run's picker, built by its kind; an unknown kind or a bad setting is a ConfigError."""
    kinds = picker_kinds()
    factory = kinds.get(setup.picker.kind)
    if factory is None:
        known = ", ".join(kinds)
        raise setup.picker.table().fail(
            "kind", f"unknown picker kind {setup.picker.kind!r}; known: {known}"
        )
    return factory(setup)
