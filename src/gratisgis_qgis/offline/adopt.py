# SPDX-License-Identifier: AGPL-3.0-or-later
"""Taking the portal's version of a conflicting row into a clone (#10).

When a row was changed on both sides, the Sync dialog offers three ways out:
overwrite the portal with the local version, skip the row for now, or "use
theirs": drop the local edit and take what the portal has. This module is the
third one.

The order matters. The local file is written first and the baseline second.
If the second step fails, the local row already equals the portal's, the
baseline still holds the old entry, and the next sync asks about the row
again; nothing is lost and nothing is marked as synced that is not. The other
order could record the portal's version as the baseline while the local row
still holds the user's edit, and the next sync would then send that edit over
the peer's without a prompt.

The pure pieces (what to write, what the baseline becomes) are separate from
``apply_portal_versions``, the only function that touches QGIS.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ..log import get_logger
from .clone import (
    PORTAL_ID_PROPERTY,
    normalize_feature_collection,
    read_baseline,
    write_baseline,
)
from .reader import _provider_origin, read_local_features
from .sync_state import INTERNAL_PROPERTIES, BaselineEntry, Conflict, LocalFeature

_log = get_logger(__name__)


def portal_features_by_id(body: Any) -> dict[str, dict[str, Any]]:
    """The portal's features from a download, keyed by feature id.

    Same shape as a clone writes: the id moved under ``_portal_id``.
    Anything that has no id is left out.
    """
    out: dict[str, dict[str, Any]] = {}
    for feature in normalize_feature_collection(body)["features"]:
        properties = feature.get("properties")
        pid = properties.get(PORTAL_ID_PROPERTY) if isinstance(properties, dict) else None
        if pid:
            out[str(pid)] = feature
    return out


class AdoptRefused(Exception):
    """"Use theirs" cannot be done safely for these rows; nothing was changed."""


def portal_field_names(portal: Mapping[str, dict[str, Any]]) -> set[str]:
    """Every property key the portal sent on any feature of the layer.

    The portal leaves out keys for fields it holds no value for, so a single
    row's keys are not the layer's fields. The union over the whole download
    is the closest thing to the portal layer's schema the download carries.
    """
    names: set[str] = set()
    for feature in portal.values():
        properties = feature.get("properties")
        if isinstance(properties, dict):
            names.update(str(k) for k in properties)
    return names


def plan_adoption(
    conflicts: Iterable[Conflict],
    portal: Mapping[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    """What "use theirs" writes and what it removes.

    A conflicting row the portal still has is written from the portal's
    version (replacing the local row, or putting it back when the person had
    deleted it locally). A row the portal no longer has is removed locally.
    """
    schema = portal_field_names(portal)
    write: list[dict[str, Any]] = []
    delete: set[str] = set()
    for conflict in conflicts:
        feature = portal.get(conflict.global_id)
        if feature is None:
            delete.add(conflict.global_id)
        else:
            # A field the portal sent no key for is empty there: write NULL,
            # or a value typed locally would survive and be recorded as synced.
            properties = dict(feature.get("properties") or {})
            for name in schema:
                properties.setdefault(name, None)
            write.append({**feature, "properties": properties})
    return write, delete


def baseline_after_adopting(
    baseline: Mapping[str, BaselineEntry],
    local: list[LocalFeature],
    adopted_ids: Iterable[str],
    deleted_ids: Iterable[str],
    stamps: Mapping[str, str | None],
) -> dict[str, BaselineEntry]:
    """The baseline once the portal's versions are in the local file.

    ``local`` is read back from the file after the write, so the recorded
    hashes are what the file now holds. Every other entry is untouched.
    """
    out = dict(baseline)
    for pid in deleted_ids:
        out.pop(pid, None)
    wanted = set(adopted_ids)
    for feature in local:
        if feature.global_id in wanted:
            out[feature.global_id] = BaselineEntry(
                attr_hash=feature.attr_hash,
                geom_hash=feature.geom_hash,
                portal_edited_at=stamps.get(feature.global_id),
            )
    return out


def adopt_portal_versions(
    layer: Any,
    gpkg_path: str,
    conflicts: Iterable[Conflict],
    portal: Mapping[str, dict[str, Any]],
    stamps: Mapping[str, str | None],
    *,
    write_local: Callable[[Any, list[dict[str, Any]], set[str]], None] | None = None,
    read_local: Callable[[Any], list[LocalFeature]] | None = None,
) -> None:
    """Take the portal's version of every conflicting row, then record it.

    Local write first, baseline second (see the module note). Raises if the
    local write fails, with nothing changed; if only the baseline write fails
    the rows already match the portal and will simply be asked about again.
    """
    conflict_list = list(conflicts)
    reader = read_local or read_local_features
    wanted = {c.global_id for c in conflict_list}
    seen: dict[str, int] = {}
    for existing in reader(layer):
        if existing.global_id in wanted:
            seen[existing.global_id] = seen.get(existing.global_id, 0) + 1
    shared = sorted(pid for pid, n in seen.items() if n > 1)
    if shared:
        raise AdoptRefused(
            f"{len(shared)} of these features exist more than once in your "
            "file (a copied feature keeps the original's id), so there is no "
            "single row to replace. Overwrite with mine or Skip instead, or "
            "delete the copy and sync again."
        )
    write, delete = plan_adoption(conflict_list, portal)
    (write_local or apply_portal_versions)(layer, write, delete)
    adopted = [str(f["properties"][PORTAL_ID_PROPERTY]) for f in write]
    local = reader(layer)
    write_baseline(
        gpkg_path,
        baseline_after_adopting(read_baseline(gpkg_path), local, adopted, delete, stamps),
    )


def apply_portal_versions(
    layer: Any, features: list[dict[str, Any]], delete_ids: set[str]
) -> None:  # pragma: no cover - needs QGIS
    """Write the portal's versions into the clone layer in one commit.

    Raises when anything fails, after rolling the edit back, so the file is
    either fully updated or untouched. The portal's GeoJSON is read through
    OGR, the same way a clone is written, so geometries and attribute types
    come out exactly as a fresh clone would have them.
    """
    from qgis.core import QgsFeature  # type: ignore[import-not-found]

    loaded = _load_through_ogr(features)
    # A table has no geometry to set; QGIS refuses a geometry change on one.
    spatial = bool(layer.isSpatial())
    fields = layer.fields()
    id_index = fields.indexOf(PORTAL_ID_PROPERTY)
    if id_index < 0:
        raise RuntimeError("the clone layer has no portal id column")
    local_fids: dict[str, int] = {}
    for existing in layer.getFeatures():
        value = existing.attribute(id_index)
        if value:
            local_fids[str(value)] = existing.id()

    if not layer.startEditing():
        raise RuntimeError("could not start editing the clone layer")
    try:
        for pid, geometry, attributes in loaded:
            fid = local_fids.get(pid)
            if fid is None:
                feature = QgsFeature(fields)
                if spatial:
                    feature.setGeometry(geometry)
                for name, value in _values_for(fields, attributes).items():
                    feature.setAttribute(fields.indexOf(name), value)
                if not layer.addFeature(feature):
                    raise RuntimeError(f"could not restore {pid}")
                continue
            if spatial and not layer.changeGeometry(fid, geometry):
                raise RuntimeError(f"could not change the geometry of {pid}")
            for name, value in _values_for(fields, attributes).items():
                if not layer.changeAttributeValue(fid, fields.indexOf(name), value):
                    raise RuntimeError(f"could not change {name} on {pid}")
        for pid in delete_ids:
            fid = local_fids.get(pid)
            if fid is not None and not layer.deleteFeature(fid):
                raise RuntimeError(f"could not delete {pid}")
        if not layer.commitChanges():
            raise RuntimeError("; ".join(layer.commitErrors()) or "commit failed")
    except Exception:
        layer.rollBack()
        raise


def _values_for(fields: Any, attributes: Mapping[str, Any]) -> dict[str, Any]:
    """What to write to each column of the local layer for one adopted row.

    Every user column the local layer has gets the portal's value, or NULL
    where the portal has none (it sends no key for an empty field, and a
    column empty on every row is in no row's keys). Those are the columns the
    baseline hash covers, so leaving one alone would let a local value be
    recorded as synced without ever being sent. That includes a column the
    person added themselves: for the adopted row it is emptied.

    The id and the portal's audit stamps are not user columns; they are
    written only when the portal sent them.
    """
    out: dict[str, Any] = {}
    names = fields.names()
    # Joined and virtual (expression) columns are listed too, and QGIS refuses
    # to write to them, which would roll back every Use theirs on such a layer.
    # Where QGIS cannot say which are stored in the file, all are kept.
    stored: set[int] | None = None
    provider = _provider_origin()
    if provider is not None:
        try:
            stored = {i for i in range(len(names)) if fields.fieldOrigin(i) == provider}
        except Exception:
            stored = None
    for index, name in enumerate(names):
        if stored is not None and index not in stored:
            continue
        if name == "fid" or name == PORTAL_ID_PROPERTY:
            continue
        if name in INTERNAL_PROPERTIES:
            if name in attributes:
                out[name] = attributes[name]
        else:
            out[name] = attributes.get(name)
    return out


def _load_through_ogr(
    features: list[dict[str, Any]],
) -> list[tuple[str, Any, dict[str, Any]]]:  # pragma: no cover - needs QGIS
    from qgis.core import QgsVectorLayer  # type: ignore[import-not-found]

    if not features:
        return []
    fd, path = tempfile.mkstemp(suffix=".geojson", prefix="gratisgis-adopt-")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"type": "FeatureCollection", "features": features}, fh)
        loader = QgsVectorLayer(path, "portal-versions", "ogr")
        if not loader.isValid():
            raise RuntimeError("the portal's features could not be read")
        names = [field.name() for field in loader.fields()]
        out: list[tuple[str, Any, dict[str, Any]]] = []
        for feature in loader.getFeatures():
            attributes = {name: feature[name] for name in names}
            pid = attributes.get(PORTAL_ID_PROPERTY)
            if pid:
                out.append((str(pid), feature.geometry(), attributes))
        return out
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)
