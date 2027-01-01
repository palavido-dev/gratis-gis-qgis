# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure-Python bucket filtering for the Browser tree.

Kept separate from `items.py` so the filtering logic can be tested
without requiring the QGIS runtime to import. `items.py` imports
the helpers from here.

A "bucket" is one of the four scope-discriminator nodes that
appear under each connection (My Content / Shared / Org / Public).
The portal's `/api/items` list endpoint already applies sharing
rules server-side; this module only re-slices the result into the
four buckets the user sees, based on access + ownership.
"""
from __future__ import annotations

import contextlib
from collections.abc import Iterable

from gratisgis_client.models.item import ItemSummary


class BucketKind:
    """String constants for the four bucket discriminators.

    Public for stable matching from the items.py + tests; the
    labels themselves live in `items.py` as a separate mapping
    (we may want to swap them for translated strings later).
    """

    MINE = "mine"
    SHARED = "shared"
    ORG = "org"
    PUBLIC = "public"


_ALL = (BucketKind.MINE, BucketKind.SHARED, BucketKind.ORG, BucketKind.PUBLIC)


def all_buckets() -> tuple[str, ...]:
    """The four bucket discriminators in display order."""
    return _ALL


def filter_for_bucket(
    items: Iterable[ItemSummary],
    kind: str,
    *,
    caller_id: str | None = None,
    shared_ids: Iterable[str] | None = None,
) -> list[ItemSummary]:
    """Slice the full items list down to one bucket's view.

    Args:
        items: every item the signed-in caller can see, as
            returned by /api/items.
        kind: one of `BucketKind.*`.
        caller_id: the signed-in user's id (the token's ``sub``
            claim) when the caller knows it. Authoritative for the
            mine / shared buckets; pass it whenever available.

    Returns:
        Items that belong in that bucket, in input order.

    Semantics:
      - **public**: items with access=public.
      - **mine**: items the caller owns, matched on ``caller_id``
        when provided. Without it, ownership is inferred via the
        most common owner_id across the result's private items
        (the portal-side share filter already removed items the
        caller can't read, so a `private` item in the result is
        necessarily owned by the caller). The inference falls back
        to an empty list when no private items are present so we
        don't misattribute an org-only roster, which is exactly why
        ``caller_id`` matters: a user who owns only org or public
        items gets an empty My Content under the fallback.
      - **shared**: items in ``shared_ids`` (the portal's
        shared-with-me answer) that the caller does not own. Without
        ``shared_ids`` (a portal too old to have that route): items
        with access=org NOT owned by the caller, an approximation.
      - **org**: items with access in {org, public}, the union of
        "anyone in my org can read this".
    """
    items_list = list(items)
    if kind == BucketKind.PUBLIC:
        return [i for i in items_list if i.access == "public"]
    if kind == BucketKind.ORG:
        return [i for i in items_list if i.access in ("org", "public")]
    me = caller_id or _infer_caller_id(items_list)
    if me is None:
        return []
    if kind == BucketKind.MINE:
        return [i for i in items_list if i.owner_id == me]
    if kind == BucketKind.SHARED:
        if shared_ids is not None:
            # The portal's own answer to "what did people share with me",
            # directly or through a group. An item can be private and
            # still be shared with me, which the guess below would miss.
            wanted = set(shared_ids)
            return [i for i in items_list if i.id in wanted and i.owner_id != me]
        return [
            i
            for i in items_list
            if i.access == "org" and i.owner_id != me
        ]
    return []


# Item types QGIS can actually consume as a layer on the canvas.
# Everything else (forms, dashboards, web apps, themes, templates,
# pick lists, boundaries, etc.) is portal-only content that has no
# QGIS rendering; hiding it from the Browser tree + search dock
# avoids cluttering both surfaces with rows the user can do
# nothing with from QGIS. The dock's "Open item properties"
# action would still work on filtered-out items, but the wider
# portal UI is the right place to read them; the plugin's job is
# to bring layers onto the canvas.
#
# Keep this list in sync with the dispatch in browser/items.py:
# _make_item() -- if a type renders as a draggable layer there,
# it belongs here too. Both spellings (kebab + snake) accepted
# defensively even though current portal API serializes snake.
QGIS_CONSUMABLE_TYPES: frozenset[str] = frozenset({
    # A map is not a single layer but it absolutely has a canvas
    # action: double-click opens the whole stack (#23). Its absence
    # from this set was the bug that shipped map opening with no map
    # visible anywhere to open.
    "map",
    "data_layer",
    "data-layer",
    "derived_layer",
    "derived-layer",
    "tile_layer",
    "tile-layer",
    "basemap",
    # ArcGIS / OGC connected services are XYZ / WMS / WFS sources
    # QGIS speaks natively, even though we don't yet have a
    # dedicated dispatch branch for each in _make_item.
    "arcgis_service",
    "arcgis-service",
    "wms_service",
    "wms-service",
    "wfs_service",
    "wfs-service",
    "service",
})


def is_qgis_consumable(item: ItemSummary) -> bool:
    """True iff the item's type is something QGIS can pull into the
    canvas as a layer. Used by the Browser tree + search dock to
    hide portal-only content (forms, dashboards, web apps, themes,
    etc.) that the plugin has no way to render.
    """
    return (item.type or "") in QGIS_CONSUMABLE_TYPES


def _infer_caller_id(items: list[ItemSummary]) -> str | None:
    """Most common owner_id among the private items in the result.

    Fallback for profiles that signed in before the token's ``sub``
    claim was captured on the connection profile; new sign-ins pass
    an explicit ``caller_id`` instead.

    The portal-side share filter already removed items the caller
    can't read, so a `private` item in the result must be owned by
    the caller. We pick the most frequent owner_id across the
    private subset rather than the first one as a small hedge
    against future API tweaks that might surface readable-via-
    explicit-share private items.
    """
    private = [i for i in items if i.access == "private"]
    if not private:
        return None
    counts: dict[str, int] = {}
    for it in private:
        counts[it.owner_id] = counts.get(it.owner_id, 0) + 1
    # max() with a tie-breaker (newer items_first) avoids
    # nondeterministic results across runs.
    return max(counts.keys(), key=lambda oid: counts[oid])


#: Plain words for the access values, shared vocabulary with the
#: sharing dialog (a test pins the two against each other).
ACCESS_LABELS: dict[str, str] = {
    "private": "Private",
    "org": "Your organization",
    "public": "Public",
}

#: Plain words for the item types a tooltip names. Anything absent
#: falls back to a tidied version of the raw type, so a new portal
#: type reads as words rather than an identifier.
_TYPE_LABELS: dict[str, str] = {
    "data_layer": "Data layer",
    "tile_layer": "Tile layer",
    "map": "Map",
    "basemap": "Basemap",
    "service": "Connected service",
    "arcgis_service": "Connected service",
    "wms_service": "Connected service",
    "wfs_service": "Connected service",
    "web_app": "Web app",
    "form": "Form",
    "geo_boundary": "Boundary",
    "pick_list": "Pick list",
    "derived_layer": "Derived layer",
}


def item_tooltip(item: ItemSummary, first_line: str = "") -> str:
    """The Browser-tree tooltip for one item, metadata not mystery.

    What someone hovering actually wants to know: what kind of thing
    this is, who can see it, when it last changed, and the id (which
    the clone Processing algorithm takes as input, so the tooltip is
    where you copy it from). ``first_line`` lets a leaf keep its own
    lead sentence, like the map item's double-click hint.

    Deliberately text-only. Thumbnails would mean a network fetch per
    hovered row on the Browser thread, and slow trees are how this
    plugin's worst bug started.
    """
    kind = (item.type or "").replace("-", "_")
    label = _TYPE_LABELS.get(kind) or kind.replace("_", " ").capitalize()
    lines = [first_line] if first_line else []
    lines.append(label)
    access_label = ACCESS_LABELS.get(item.access or "")
    if access_label:
        lines.append(f"Shared with: {access_label}")
    updated = getattr(item, "updated_at", None)
    if updated is not None:
        with contextlib.suppress(TypeError, ValueError):
            lines.append(f"Updated {updated:%Y-%m-%d}")
    lines.append(f"Item id: {item.id}")
    return "\n".join(lines)
