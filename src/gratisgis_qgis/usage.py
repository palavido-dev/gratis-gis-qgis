# SPDX-License-Identifier: AGPL-3.0-or-later
""""What uses this": the items that reference a layer or map.

Words follow the ArcGIS Pro add-in so a person using both reads the
same thing. The portal only lists what the caller may open, which the
message says when nothing is found.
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
            if "403" not in str(exc) and getattr(exc, "status", None) != 403:
                usage.collections_error = describe_error(exc)
            else:
                usage.collections_hidden = True
    return usage


def _sentence(text: str) -> str:
    """``text`` with exactly one full stop at the end."""
    return text.rstrip().rstrip(".") + "."


def _collections_line(usage: Usage) -> str:
    if usage.collections_hidden:
        return ""
    if usage.collections_error is not None:
        return _sentence(
            f"Data collections that use this map could not be checked: {usage.collections_error}"
        )
    n = usage.collection_count
    if n <= 0:
        return "No data collection you can see follows this map."
    titles = ", ".join(usage.collections)
    noun = "data collection follows" if n == 1 else "data collections follow"
    return (
        f"{n} {noun} this map: {titles}. "
        "Changes to its layers reach crews in the field."
    )


def usage_text(title: str, usage: Usage) -> str:
    """The message shown for one item."""
    parts: list[str] = []
    if usage.dependents_error is not None:
        parts.append(
            _sentence(f'What uses "{title}" could not be checked: {usage.dependents_error}')
        )
    elif usage.dependents:
        rows = [
            f"{_type_word(d.get('type'))}: "
            f"{d.get('title') or d.get('id')}"
            for d in sorted(usage.dependents, key=lambda d: str(d.get("title") or "").lower())
        ]
        parts.append(f'Used by ({len(rows)}):\n' + "\n".join(rows))
    else:
        parts.append(
            f'No item you can open uses "{title}". Items you cannot open may still use it.'
        )
    if usage.is_map and (line := _collections_line(usage)):
        parts.append(line)
    return "\n\n".join(parts)
