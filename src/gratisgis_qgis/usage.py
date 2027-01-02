# SPDX-License-Identifier: AGPL-3.0-or-later
""""What uses this": the items that reference a layer or map.

Words follow the ArcGIS Pro add-in so a person using both reads the
same thing. The portal only lists what the caller may open, which the
window says in a note.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_TYPE_WORDS = {
    "map": "Map",
    "data_layer": "Data layer",
    "data_collection": "Data collection",
    "dashboard": "Dashboard",
    "form": "Form",
    "web_app": "Web app",
    "tile_layer": "Tile layer",
    "basemap": "Basemap",
    "service": "Service",
}


def _type_word(raw: object) -> str:
    key = str(raw or "item")
    return _TYPE_WORDS.get(key) or key.replace("_", " ").capitalize()


@dataclass
class Usage:
    """What a lookup found. ``*_error`` holds the portal's words when a
    lookup failed, so a failure is never shown as "nothing uses it"."""

    dependents: list[dict[str, Any]] = field(default_factory=list)
    dependents_error: str | None = None
    is_map: bool = False
    collections: list[str] = field(default_factory=list)
    collection_count: int = 0
    collections_error: str | None = None
    collections_hidden: bool = False


def fetch_usage(client: Any, item_id: str, item_type: str, describe_error: Any) -> Usage:
    """Ask the portal. Each lookup fails on its own, in words."""
    usage = Usage(is_map=item_type == "map")
    try:
        usage.dependents = list(client.items.dependents(item_id))
    except Exception as exc:
        usage.dependents_error = describe_error(exc)
    if usage.is_map:
        try:
            body = client.items.collection_use(item_id)
            rows = body.get("collections")
            usage.collections = [
                str(r.get("title") or r.get("id"))
                for r in (rows if isinstance(rows, list) else [])
                if isinstance(r, dict)
            ]
            count = body.get("count")
            usage.collection_count = count if isinstance(count, int) else len(usage.collections)
        except Exception as exc:
            # Only editors may ask which collections follow a map; for
            # anyone else that line is left out rather than shown as a
            # failure on every map.
            if getattr(exc, "status", None) != 403:
                usage.collections_error = describe_error(exc)
            else:
                usage.collections_hidden = True
    return usage


def _sentence(text: str) -> str:
    """``text`` with exactly one full stop at the end."""
    return text.rstrip().rstrip(".") + "."


# What the window shows. Words and order follow the ArcGIS Pro add-in.
_KINDS: tuple[tuple[str, str], ...] = (
    ("map", "Maps"),
    ("data_collection", "Data collections"),
    ("dashboard", "Dashboards"),
    ("web_app", "Apps"),
)
_OTHER = "Other"
_ACCESS = {"private": "Private", "org": "Your organization", "public": "Public"}
_SINGULAR = {
    "Maps": "map",
    "Data collections": "data collection",
    "Dashboards": "dashboard",
    "Apps": "app",
    "Other": "other item",
}
_PLURAL = {"Other": "other items"}
NOT_LISTED_NOTE = "Items you can't open are not listed here."


def _kind_heading(raw: object) -> str:
    key = str(raw or "")
    for kind, heading in _KINDS:
        if key == kind:
            return heading
    return _OTHER


def access_word(raw: object) -> str:
    """The portal's own word for who can see an item."""
    return _ACCESS.get(str(raw or ""), "")


def updated_word(raw: object) -> str:
    """``Dec 3, 2026`` from an ISO time, or "" when it is not one."""
    text = str(raw or "")[:10]
    try:
        year, month, day = (int(x) for x in text.split("-"))
        names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        return f"{names[month - 1]} {day}, {year}"
    except (ValueError, IndexError):
        return ""


def row_detail(row: dict[str, Any]) -> str:
    """Second line of a row: "Shared with Your organization, Updated Dec 3, 2026"."""
    bits: list[str] = []
    if who := access_word(row.get("access")):
        bits.append(f"Shared with {who}")
    if when := updated_word(row.get("updatedAt")):
        bits.append(f"Updated {when}")
    return " \u00b7 ".join(bits)


def grouped_rows(usage: Usage) -> list[tuple[str, list[dict[str, Any]]]]:
    """Dependents by kind in the fixed order, each sorted by title."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in usage.dependents:
        buckets.setdefault(_kind_heading(row.get("type")), []).append(row)
    order = [h for _k, h in _KINDS] + [_OTHER]
    return [
        (h, sorted(buckets[h], key=lambda r: str(r.get("title") or "").lower()))
        for h in order
        if h in buckets
    ]


def _count_phrase(heading: str, n: int) -> str:
    word = _SINGULAR[heading] if n == 1 else _PLURAL.get(heading, heading.lower())
    return f"{n} {word}"


def summary_line(usage: Usage) -> str:
    """"Used by 2 maps and 1 data collection", "Nothing uses this yet",
    or "" when the lookup failed (the warning says so)."""
    if usage.dependents_error is not None:
        return ""
    groups = grouped_rows(usage)
    if not groups:
        if usage.is_map and usage.collections_error is not None:
            return ""
        if usage.is_map and not usage.collections_hidden and usage.collection_count > 0:
            return f"Used by {_count_phrase('Data collections', usage.collection_count)}"
        return "Nothing uses this yet"
    parts = [_count_phrase(h, len(rows)) for h, rows in groups]
    joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"Used by {joined}"


def warning_line(usage: Usage) -> str:
    """The one highlighted line, or "" when nothing needs attention."""
    if usage.dependents_error is not None:
        return _sentence(f"What uses this could not be checked ({usage.dependents_error})")
    if not usage.is_map or usage.collections_hidden:
        return ""
    if usage.collections_error is not None:
        return _sentence(
            "Data collections that use this map could not be checked "
            f"({usage.collections_error})"
        )
    n = usage.collection_count
    if n <= 0:
        return ""
    lead = "1 data collection follows" if n == 1 else f"{n} data collections follow"
    return f"{lead} this map. Changes to its layers reach crews in the field."


def type_heading(item_type: str) -> str:
    """Line under the item name: "Map", "Layer", "Data collection"."""
    if item_type == "data_layer":
        return "Layer"
    return _type_word(item_type)


def item_page_url(portal_url: str, item_id: str) -> str:
    """The portal's page for one item."""
    from urllib.parse import quote

    return f"{portal_url.rstrip('/')}/items/{quote(item_id, safe='')}"
