# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a portal map layer's look says, in QGIS terms (pure, no QGIS).

Used when a portal map is opened: the layer filter becomes a QGIS
expression, the zoom limits become scale limits, and anything that
cannot be converted is named so the open notice can say so. Nothing
here is ever written back to the portal.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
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


def _day(value: str) -> str | None:
    """The calendar day a value starts with (portal filterDateDay), or None."""
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", value.strip())
    if not match:
        return None
    try:
        date(int(match[1]), int(match[2]), int(match[3]))
    except ValueError:
        return None
    return f"{match[1]}-{match[2]}-{match[3]}"


def _clause(clause: Mapping[str, Any]) -> str | None:
    """One clause as a QGIS expression; None when QGIS cannot say it.

    Matches the portal's own evaluator: "not equal" and "does not
    contain" keep features with no value, and a value that starts
    with a calendar day compares days only.
    """
    field = str(clause.get("field") or "")
    op = str(clause.get("op") or "")
    value = str(clause.get("value") if clause.get("value") is not None else "")
    if field.startswith("_"):
        return None
    name = _quote_field(field)
    if op == "is-null":
        return f"{name} IS NULL"
    if op == "is-not-null":
        return f"{name} IS NOT NULL"
    if op == "contains":
        return f"strpos(lower({name}), lower({_quote_value(value)})) > 0"
    if op == "not-contains":
        return f"({name} IS NULL OR strpos(lower({name}), lower({_quote_value(value)})) = 0)"
    if op == "==":
        return f"{name} = {_quote_value(value)}"
    if op == "!=":
        return f"({name} IS NULL OR {name} <> {_quote_value(value)})"
    symbol = _COMPARE.get(op)
    if symbol is None or op == "equals-loose":
        # equals-loose folds accents, which QGIS expressions cannot.
        return None
    day = _day(value)
    if day is not None:
        text = f"to_string({name})"
        stored = f"CASE WHEN regexp_match({text}, '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}') > 0 THEN left({text}, 10) END"
        return f"({stored}) {symbol} {_quote_value(day)}"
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
        if not str(clause.get("field") or ""):
            continue  # mid-edit in the portal, which skips it too
        text = _clause(clause)
        if text is None:
            return "", False
        parts.append(f"({text})")
    if not parts:
        return "", True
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


def effective_zoom_limits(
    entry: Mapping[str, Any], layers_by_id: Mapping[str, Mapping[str, Any]]
) -> tuple[float | None, float | None]:
    """A layer's zoom limits with those of the groups above it.

    Same rule as the portal's effectiveLayerScale: the largest minimum
    and the smallest maximum. QGIS groups have no scale limits, so each
    layer takes the combined values.
    """
    low, high = zoom_limits(entry.get("scale"))
    seen = {str(entry.get("id") or "")}
    parent_id = str(entry.get("groupId") or "")
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parent = layers_by_id.get(parent_id)
        source = parent.get("source") if parent else None
        if parent is None or not isinstance(source, dict) or source.get("kind") != "group":
            break
        p_low, p_high = zoom_limits(parent.get("scale"))
        if p_low is not None:
            low = p_low if low is None else max(low, p_low)
        if p_high is not None:
            high = p_high if high is None else min(high, p_high)
        parent_id = str(parent.get("groupId") or "")
    return low, high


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
