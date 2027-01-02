# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a portal map layer's look says, in QGIS terms (pure, no QGIS).

Used when a portal map is opened: the layer filter becomes a QGIS
expression, the zoom limits become scale limits, and anything that
cannot be converted is named so the open notice can say so. Nothing
here is ever written back to the portal.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_COMPARE = {"==": "=", "!=": "<>", ">": ">", ">=": ">=", "<": "<", "<=": "<="}


def _quote_value(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _quote_field(field: str) -> str:
    return '"' + field.replace('"', '""') + '"'


def _number(value: str) -> str | None:
    try:
        float(value)
    except ValueError:
        return None
    return value.strip()


def _clause(clause: Mapping[str, Any]) -> str | None:
    field = str(clause.get("field") or "")
    op = str(clause.get("op") or "")
    value = str(clause.get("value") if clause.get("value") is not None else "")
    if not field or field.startswith("_"):
        return None
    name = _quote_field(field)
    if op == "is-null":
        return f"{name} IS NULL"
    if op == "is-not-null":
        return f"{name} IS NOT NULL"
    if op == "contains":
        return f"strpos(lower({name}), lower({_quote_value(value)})) > 0"
    if op == "not-contains":
        return f"strpos(lower({name}), lower({_quote_value(value)})) = 0"
    if op == "equals-loose":
        return f"lower({name}) = lower({_quote_value(value)})"
    symbol = _COMPARE.get(op)
    if symbol is None:
        return None
    if op in ("==", "!="):
        return f"{name} {symbol} {_quote_value(value)}"
    number = _number(value)
    return f"{name} {symbol} {number if number is not None else _quote_value(value)}"


def filter_expression(portal_filter: Any) -> tuple[str, bool]:
    """(QGIS expression, converted). ("", True) when the layer has no filter.

    A filter is converted whole or not at all: dropping one clause of
    an "any" filter would show the wrong features, so a clause QGIS
    cannot express (such as a list of picked features) leaves the
    layer unfiltered and the caller names it.
    """
    if not isinstance(portal_filter, dict):
        return "", True
    raw = portal_filter.get("clauses")
    clauses = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    if not clauses:
        return "", True
    parts: list[str] = []
    for clause in clauses:
        text = _clause(clause)
        if text is None:
            return "", False
        parts.append(f"({text})")
    joiner = " OR " if portal_filter.get("combinator") == "any" else " AND "
    return joiner.join(parts), True


def zoom_limits(scale: Any) -> tuple[float | None, float | None]:
    """(minZoom, maxZoom) of a portal layer's scale block, None = no limit."""
    if not isinstance(scale, dict):
        return None, None

    def one(key: str) -> float | None:
        value = scale.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    return one("minZoom"), one("maxZoom")


def not_converted(entry: Mapping[str, Any], *, filter_ok: bool = True) -> list[str]:
    """Short names of what this layer has that QGIS does not take over."""
    names: list[str] = []
    if not filter_ok:
        names.append("a filter")
    labels = entry.get("labels")
    if isinstance(labels, dict) and labels.get("enabled"):
        names.append("labels")
    popup = entry.get("popup")
    if isinstance(popup, dict) and popup.get("enabled"):
        names.append("pop-ups")
    if entry.get("timeFilter"):
        names.append("a time filter")
    if entry.get("scaledSymbology"):
        names.append("looks by zoom")
    if entry.get("expressions"):
        names.append("calculated fields")
    renderer = entry.get("renderer")
    if isinstance(renderer, dict) and renderer.get("kind") not in (
        None, "simple", "unique-values", "class-breaks", "time-bins",
    ):
        names.append("its colors")
    return names


def gap_line(title: str, names: list[str]) -> str:
    """One line for a layer: what the portal map has that QGIS left out."""
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    verb = "stays" if len(names) == 1 and names[0].startswith("a ") else "stay"
    return f"{title}: {listed} {verb} in the portal."
