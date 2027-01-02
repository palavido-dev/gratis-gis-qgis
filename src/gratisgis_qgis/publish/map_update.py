# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update a map that is already on the portal from the QGIS project.

The stored map is the source of truth for everything the person set up
on the portal: a layer that is still in the project is kept exactly as
stored (styling, pop-ups, labels, field marks, its id), and the
project only adds what is new. Nothing is taken out unless the person
says so, and the words match the ArcGIS Pro add-in.

Pure functions, no Qt: the dialog does the asking and the writing.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from gratisgis_client.errors import PortalError

# Texts shared with the ArcGIS Pro add-in.
NO_LAYER_LIST = (
    "The map on the portal has no layer list the plugin can read, "
    "so nothing was changed."
)
NO_UPDATED_TIME = (
    "The portal did not say when the map last changed, "
    "so it cannot be updated safely."
)
CHANGED_ON_PORTAL = (
    "The map was changed on the portal after it was read, so nothing was "
    "written. Open the update again to start from the latest version."
)
TOO_OLD = (
    "This portal is too old to update a map safely. It needs version 2.7.0 or later."
)
STYLING_KEPT = (
    "Styling on the portal was kept for every layer that was already there. "
    "Restyling in QGIS does not change it."
)


def collections_unchecked(why: str) -> str:
    return (
        "Data collections that use this map could not be checked "
        f"({why.rstrip('.')}), so nothing was changed."
    )


def _norm_url(url: object) -> str:
    """A service URL compared without case, query string or trailing slash."""
    return str(url or "").split("?", 1)[0].rstrip("/").lower()


def same_source(a: object, b: object) -> bool:
    """Whether two layer sources draw the same thing.

    Stored sources carry extra keys (tile URL, bounding box, a resolved
    service item), so comparing them whole would make a layer that is
    still in the project look new. A data layer is its item and layer
    key (a missing key on either side means the item's only layer); a
    tile layer is its item; a service is its URL (normalised) and layer.
    """
    if not isinstance(a, dict) or not isinstance(b, dict):
        return a == b
    kind = a.get("kind")
    if kind != b.get("kind"):
        return False
    if kind == "data-layer":
        if a.get("itemId") != b.get("itemId"):
            return False
        ka, kb = a.get("layerKey"), b.get("layerKey")
        return not ka or not kb or ka == kb
    if kind == "tile":
        return a.get("itemId") == b.get("itemId")
    if kind == "arcgis-rest":
        return _norm_url(a.get("url")) == _norm_url(b.get("url")) and str(
            a.get("layerId")
        ) == str(b.get("layerId"))
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(
        b, sort_keys=True, default=str
    )


def _unique_id(wanted: object, taken: set[str]) -> str:
    """An entry id no stored entry uses: the server matches field marks
    on entry id, so a fresh layer must never inherit one."""
    base = str(wanted or "layer")
    candidate, n = base, 1
    while candidate in taken:
        n += 1
        candidate = f"{base}-{n}"
    taken.add(candidate)
    return candidate


def _has_mark(entry: dict[str, Any]) -> bool:
    interactions = entry.get("interactions")
    return isinstance(interactions, dict) and interactions.get("editingEnabled") is True


def _title(entry: dict[str, Any]) -> str:
    return str(entry.get("title") or entry.get("id") or "a layer")


@dataclass
class MapMerge:
    data: dict[str, Any]
    kept: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    marks_lost: list[str] = field(default_factory=list)
    left_in_place: list[str] = field(default_factory=list)

    def report(self) -> list[str]:
        """The result lines, as the Pro add-in words them."""
        lines: list[str] = []
        if self.kept:
            lines.append(
                "Kept as they are on the portal (styling, pop-ups, field marks): "
                + ", ".join(self.kept) + "."
            )
        if self.added:
            lines.append(
                "Added at the top (not marked for field work): "
                + ", ".join(self.added) + "."
            )
        if self.removed:
            lines.append("Taken out: " + ", ".join(self.removed) + ".")
        if self.marks_lost:
            lines.append(
                "These had a field mark, so crews lose them: "
                + ", ".join(self.marks_lost) + "."
            )
        if self.left_in_place:
            lines.append(
                "On the portal map but not in this QGIS project, so left in place: "
                + ", ".join(self.left_in_place) + "."
            )
        if self.kept:
            lines.append(STYLING_KEPT)
        return lines


def _names(titles: list[str], limit: int = 3) -> str:
    shown = ", ".join(titles[:limit])
    more = len(titles) - limit
    return f"{shown} and {more} more" if more > 0 else shown


def _layers(n: int) -> str:
    return f"{n} layer" if n == 1 else f"{n} layers"


def preview_lines(merge: MapMerge) -> list[str]:
    """What an update would do, in the Update map window's words."""
    lines: list[str] = []
    if merge.added:
        lines.append(f"Adds {_layers(len(merge.added))}: {_names(merge.added)}")
    else:
        lines.append("Nothing new to add")
    if merge.removed:
        lines.append(f"Takes out {_layers(len(merge.removed))}: {_names(merge.removed)}")
    stay = len(merge.kept) + len(merge.left_in_place)
    lines.append(
        "1 layer stays as it is" if stay == 1 else f"{stay} layers stay as they are"
    )
    lines.append("Styling on the portal won't change.")
    return lines


def preview_warning(collection_count: int, adding: bool = True) -> str:
    """The one highlighted line, only when data collections follow the map
    and layers are being added."""
    if collection_count <= 0 or not adding:
        return ""
    lead = (
        "1 data collection follows"
        if collection_count == 1
        else f"{collection_count} data collections follow"
    )
    return (
        f"{lead} this map. Crews can't collect on new layers until you turn "
        "editing on for them in the portal map."
    )


def stored_layers(stored: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The stored map's layer list, or None when it has none to read."""
    layers = stored.get("layers")
    if not isinstance(layers, list):
        return None
    return [dict(e) for e in layers if isinstance(e, dict)]


def removal_candidates(
    stored: dict[str, Any], project_data: dict[str, Any]
) -> list[dict[str, Any]]:
    """Stored layers whose source is no longer in the project."""
    old = stored_layers(stored) or []
    wanted = [e.get("source") for e in project_data.get("layers", []) if isinstance(e, dict)]
    return [e for e in old if not any(same_source(e.get("source"), w) for w in wanted)]


def merge_map(
    stored: dict[str, Any],
    project_data: dict[str, Any],
    *,
    remove_missing: bool = False,
) -> MapMerge:
    """Stored map plus what the project adds.

    Every other top-level setting (camera, basemap, ...) stays as
    stored. ``layers[0]`` is the top layer, so new layers go first.
    """
    old = stored_layers(stored)
    if old is None:
        raise ValueError(NO_LAYER_LIST)
    new_layers = [e for e in project_data.get("layers", []) if isinstance(e, dict)]
    taken_ids = {str(e.get("id")) for e in old}

    result = MapMerge(data=dict(stored))
    matched_ids: set[int] = set()
    added_entries: list[dict[str, Any]] = []
    for entry in new_layers:
        hit = next(
            (
                o
                for o in old
                if id(o) not in matched_ids
                and same_source(o.get("source"), entry.get("source"))
            ),
            None,
        )
        if hit is not None:
            matched_ids.add(id(hit))
            result.kept.append(_title(hit))
        else:
            fresh = json.loads(json.dumps(entry))
            fresh["id"] = _unique_id(fresh.get("id"), taken_ids)
            interactions = fresh.setdefault("interactions", {})
            if isinstance(interactions, dict):
                interactions["editingEnabled"] = False
            added_entries.append(fresh)
            result.added.append(_title(fresh))

    final: list[dict[str, Any]] = list(added_entries)
    for entry in old:
        if id(entry) in matched_ids:
            final.append(entry)
        elif remove_missing:
            result.removed.append(_title(entry))
            if _has_mark(entry):
                result.marks_lost.append(_title(entry))
        else:
            final.append(entry)
            result.left_in_place.append(_title(entry))
    result.data["layers"] = final
    return result


class UpdateRefused(Exception):
    """Nothing was written; the message says why, in words to show."""


@dataclass
class UpdateReading:
    title: str
    data: dict[str, Any]
    updated_at: str
    collection_count: int
    collection_titles: list[str]


def read_for_update(client: Any, item_id: str) -> UpdateReading:
    """Read the stored map and ask who follows it, before anything is
    written. Any gap stops the update: no layer list, no updated time,
    or a collection lookup that did not answer (never read as "none")."""
    body = client.items.get_raw(item_id)
    data = body.get("data")
    if not isinstance(data, dict) or stored_layers(data) is None:
        raise UpdateRefused(NO_LAYER_LIST)
    updated_at = body.get("updatedAt")
    if not isinstance(updated_at, str) or not updated_at:
        raise UpdateRefused(NO_UPDATED_TIME)
    try:
        use = client.items.collection_use(item_id)
    except Exception as exc:
        raise UpdateRefused(collections_unchecked(str(exc))) from exc
    rows = use.get("collections") if isinstance(use, dict) else None
    titles = [
        str(r.get("title") or r.get("id"))
        for r in (rows if isinstance(rows, list) else [])
        if isinstance(r, dict)
    ]
    count = use.get("count") if isinstance(use, dict) else None
    return UpdateReading(
        title=str(body.get("title") or "this map"),
        data=data,
        updated_at=updated_at,
        collection_count=count if isinstance(count, int) else len(titles),
        collection_titles=titles,
    )


def write_update(client: Any, item_id: str, data: dict[str, Any], updated_at: str) -> None:
    """Write the merged map, but only if it is still the one that was read."""
    try:
        client.items.update(item_id, data=data, expected_updated_at=updated_at)
    except PortalError as exc:
        if exc.status == 409:
            raise UpdateRefused(CHANGED_ON_PORTAL) from exc
        if exc.status == 400 and "expectedUpdatedAt" in str(exc):
            # Portals before 2.7.0 do not know the field and refuse the
            # whole request, so nothing was written.
            raise UpdateRefused(TOO_OLD) from exc
        raise
