# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the publish-project-as-map translator.

The translator is pure-Python by design (the publish dialog
gathers QGIS state and hands in dataclasses) so these tests
exercise it without a QGIS runtime in the import path.
"""
from __future__ import annotations

from typing import Any

import pytest

from gratisgis_qgis.browser.uris import oapif_uri, vector_tile_uri
from gratisgis_qgis.publish.project_to_map import (
    CanvasLayer,
    CanvasViewport,
    MapTranslation,
    PortalIndex,
    PortalServiceRef,
    ProjectSnapshot,
    SkippedLayer,
    publish_summary,
    translate,
)

PORTAL = "https://portal.example"


def _snapshot(*layers: CanvasLayer, title: str = "Test map") -> ProjectSnapshot:
    return ProjectSnapshot(
        title=title,
        layers=list(layers),
        viewport=CanvasViewport(center_lng=-80.5, center_lat=38.2, zoom=10.0),
    )


def _oapif_layer(item_id: str, name: str = "Parcels", **kw: Any) -> CanvasLayer:
    return CanvasLayer(
        name=name,
        source_uri=oapif_uri(PORTAL, item_id),
        provider="OAPIF",
        visible=kw.get("visible", True),
        opacity=kw.get("opacity", 1.0),
    )


def _tile_layer(item_id: str, name: str = "Parcels MVT", **kw: Any) -> CanvasLayer:
    return CanvasLayer(
        name=name,
        source_uri=vector_tile_uri(PORTAL, item_id),
        provider="vectortile",
        visible=kw.get("visible", True),
        opacity=kw.get("opacity", 1.0),
    )


class TestCapturedSymbologyRidesAlong:
    """#26: the snapshot carries captured style; translate writes it."""

    def test_a_captured_style_and_renderer_are_emitted(self) -> None:
        layer = _oapif_layer("abc-123")
        styled = CanvasLayer(
            name=layer.name, source_uri=layer.source_uri,
            provider=layer.provider, visible=True, opacity=1.0,
            portal_style={"polygon": {"fillColor": "#639922"}},
            portal_renderer={"kind": "simple"},
        )
        emitted = translate(_snapshot(styled)).data["layers"][0]
        assert emitted["style"] == {"polygon": {"fillColor": "#639922"}}
        assert emitted["renderer"] == {"kind": "simple"}

    def test_no_capture_means_no_style_key_at_all(self) -> None:
        """Absent, not null: the portal merges defaults for a missing
        key, and a null would be a schema violation."""
        emitted = translate(_snapshot(_oapif_layer("abc-123"))).data["layers"][0]
        assert "style" not in emitted
        assert "renderer" not in emitted


class TestRecognizedLayers:
    def test_oapif_layer_resolves_to_data_layer_source(self) -> None:
        # OAPIF is the canonical provider for portal data_layer items,
        # so the translator should produce a {"kind": "data-layer",
        # "itemId": ...} source block.
        snap = _snapshot(_oapif_layer("abc-123", "Parcels"))
        result = translate(snap)

        assert len(result.data["layers"]) == 1
        layer = result.data["layers"][0]
        assert layer["title"] == "Parcels"
        assert layer["visible"] is True
        assert layer["opacity"] == 1.0
        assert layer["source"] == {"kind": "data-layer", "itemId": "abc-123"}
        assert result.skipped == []

    def test_vector_tile_layer_resolves_to_data_layer_source(self) -> None:
        # Tile-served layers project onto data-layer too (see comment
        # in _resolve_layer). This test pins that behavior so the day
        # we add a real "tile-layer" source kind we'll trip here and
        # update consciously rather than silently re-shape payloads.
        snap = _snapshot(_tile_layer("xyz-789", "Roads"))
        result = translate(snap)

        assert len(result.data["layers"]) == 1
        layer = result.data["layers"][0]
        assert layer["source"] == {"kind": "data-layer", "itemId": "xyz-789"}
        assert result.skipped == []

    def test_layer_id_carries_position_and_name(self) -> None:
        # The id is unique in the map and readable: position plus name.
        snap = _snapshot(_oapif_layer("abc-123", "My Parcels"))
        result = translate(snap)
        assert result.data["layers"][0]["id"] == "qgis-0-my_parcels"

    def test_two_layers_with_the_same_name_get_different_ids(self) -> None:
        snap = _snapshot(
            _oapif_layer("abc-123", "Parcels"), _oapif_layer("def-456", "Parcels")
        )
        ids = [lyr["id"] for lyr in translate(snap).data["layers"]]
        assert len(set(ids)) == 2

    def test_a_skipped_layer_does_not_leave_a_gap_in_the_ids(self) -> None:
        snap = _snapshot(
            _oapif_layer("abc-123", "A"),
            CanvasLayer(name="Local", source_uri="/x.shp", provider="ogr", visible=True),
            _oapif_layer("def-456", "B"),
        )
        ids = [lyr["id"] for lyr in translate(snap).data["layers"]]
        assert ids == ["qgis-0-a", "qgis-1-b"]

    def test_every_layer_carries_the_settings_blocks(self) -> None:
        layer = translate(_snapshot(_oapif_layer("abc-123", "A"))).data["layers"][0]
        for key in ("popup", "interactions", "labels", "search", "filter", "scale", "access"):
            assert key in layer
        assert layer["labels"]["enabled"] is False
        assert layer["filter"] is None
        assert layer["scale"]["minZoom"] is None and layer["scale"]["maxZoom"] is None

    def test_scale_range_becomes_zoom_with_the_portal_formula(self) -> None:
        # 1:24,000 at 40N is zoom 13.2 in the portal (the Pro add-in's test pins the same).
        lyr = CanvasLayer(
            name="A",
            source_uri=_oapif_layer("abc-123", "A").source_uri,
            provider="OAPIF",
            visible=True,
            min_scale=24000.0,
            max_scale=1000.0,
        )
        snap = ProjectSnapshot(
            title="t", layers=[lyr], viewport=CanvasViewport(-80.0, 40.0, 10.0)
        )
        scale = translate(snap).data["layers"][0]["scale"]
        assert scale["minZoom"] == 13.2
        assert scale["maxZoom"] == pytest.approx(17.8, abs=0.05)

    def test_captured_labels_are_merged_over_the_defaults(self) -> None:
        lyr = CanvasLayer(
            name="A",
            source_uri=_oapif_layer("abc-123", "A").source_uri,
            provider="OAPIF",
            visible=True,
            portal_labels={"enabled": True, "template": "{{name}}", "size": 14.7},
        )
        labels = translate(_snapshot(lyr)).data["layers"][0]["labels"]
        assert labels["enabled"] is True
        assert labels["template"] == "{{name}}"
        assert labels["haloColor"] == "#ffffff"

    def test_layered_collection_id_splits_to_itemid_layerkey(self) -> None:
        # Multi-layer items use the `<itemId>__<layerKey>` collection
        # id form per docs/ogc-api-strategy.md. The portal
        # MapLayerSource for `data-layer` takes itemId + optional
        # layerKey as separate fields, so the translator splits.
        snap = _snapshot(_oapif_layer("abc__roads", "Roads"))
        source = translate(snap).data["layers"][0]["source"]
        assert source["itemId"] == "abc"
        assert source["layerKey"] == "roads"

    def test_visibility_and_opacity_propagate(self) -> None:
        snap = _snapshot(
            _oapif_layer("a", "Hidden", visible=False, opacity=0.5),
        )
        out = translate(snap).data["layers"][0]
        assert out["visible"] is False
        assert out["opacity"] == 0.5

    def test_opacity_is_clamped_to_unit_interval(self) -> None:
        # Belt-and-suspenders: opacity values from old projects can
        # exceed [0, 1] (especially the QML 0..255 convention if a
        # caller forgets to normalize). The translator should never
        # let an out-of-range value reach the portal.
        snap = _snapshot(
            CanvasLayer(
                name="OverBright",
                source_uri=oapif_uri(PORTAL, "a"),
                provider="OAPIF",
                visible=True,
                opacity=4.2,
            ),
            CanvasLayer(
                name="Negative",
                source_uri=oapif_uri(PORTAL, "b"),
                provider="OAPIF",
                visible=True,
                opacity=-0.3,
            ),
        )
        result = translate(snap)
        opacities = [lyr["opacity"] for lyr in result.data["layers"]]
        assert opacities == [1.0, 0.0]


class TestSkippedLayers:
    def test_unknown_provider_is_skipped(self) -> None:
        snap = _snapshot(
            CanvasLayer(
                name="Mystery",
                source_uri="something://opaque",
                provider="mystery",
                visible=True,
            )
        )
        result = translate(snap)
        assert result.data["layers"] == []
        assert len(result.skipped) == 1
        skipped = result.skipped[0]
        assert isinstance(skipped, SkippedLayer)
        assert skipped.name == "Mystery"
        # A reason, in words a user can act on. Deliberately NOT
        # asserting that it echoes the provider key: these strings are
        # read by someone who wants their map published, not by
        # someone debugging QGIS.
        assert "layer" in skipped.reason.lower()
        assert skipped.reason.endswith(".")

    def test_external_service_layer_has_specific_skip_reason(self) -> None:
        # External services (WMS, ArcGIS Feature Server, etc.) are a
        # known case with a known fix, and the reason should name the
        # fix rather than leaving the user to guess.
        snap = _snapshot(
            CanvasLayer(
                name="Census Tracts",
                source_uri="contextualWMSLegend=0&...",
                provider="wms",
                visible=True,
            )
        )
        result = translate(snap)
        assert len(result.skipped) == 1
        reason = result.skipped[0].reason.lower()
        assert "outside service" in reason
        assert "portal" in reason

    def test_local_file_layer_has_specific_skip_reason(self) -> None:
        # OGR (shapefile, GeoJSON, etc.) and memory layers can't be
        # published as-is; the user needs to ingest the data through
        # the Phase 3 vector-publish flow first. The skip reason
        # should point at that.
        snap = _snapshot(
            CanvasLayer(
                name="My Shapefile",
                source_uri="/Users/me/data/parcels.shp",
                provider="ogr",
                visible=True,
            )
        )
        result = translate(snap)
        assert len(result.skipped) == 1
        reason = result.skipped[0].reason.lower()
        assert "publish" in reason or "data_layer" in reason

    def test_oapif_layer_pointing_at_unknown_host_is_skipped(self) -> None:
        # An OAPIF URI is necessary but not sufficient: if the URL
        # doesn't end in our `/api/public/ogc` suffix the translator
        # has no way to know which portal item it maps to.
        snap = _snapshot(
            CanvasLayer(
                name="Foreign OAPIF",
                source_uri="url='https://elsewhere.example/oapif' typename='foo'",
                provider="OAPIF",
                visible=True,
            )
        )
        result = translate(snap)
        assert result.data["layers"] == []
        assert len(result.skipped) == 1

    def test_vector_tile_with_wrong_template_is_skipped(self) -> None:
        snap = _snapshot(
            CanvasLayer(
                name="Foreign MVT",
                source_uri="type=xyz&url=https://elsewhere/tiles/{z}/{x}/{y}",
                provider="vectortile",
                visible=True,
            )
        )
        result = translate(snap)
        assert result.data["layers"] == []
        assert len(result.skipped) == 1


class TestLayerOrder:
    def test_layer_order_is_preserved(self) -> None:
        # Portal MapData.layers and QGIS layer-tree share the same
        # bottom-up draw convention, and the publish dialog hands the
        # snapshot in canvas order. The translator must not reorder.
        snap = _snapshot(
            _oapif_layer("a", "Bottom"),
            _oapif_layer("b", "Middle"),
            _oapif_layer("c", "Top"),
        )
        names = [lyr["title"] for lyr in translate(snap).data["layers"]]
        assert names == ["Bottom", "Middle", "Top"]

    def test_skipped_layers_do_not_shift_published_order(self) -> None:
        # Skipped layers are removed from the output entirely; the
        # remaining layers preserve their relative order.
        snap = _snapshot(
            _oapif_layer("a", "First"),
            CanvasLayer(
                name="Skipped",
                source_uri="/tmp/foo.shp",
                provider="ogr",
                visible=True,
            ),
            _oapif_layer("b", "Last"),
        )
        result = translate(snap)
        names = [lyr["title"] for lyr in result.data["layers"]]
        assert names == ["First", "Last"]
        assert [s.name for s in result.skipped] == ["Skipped"]


class TestViewportAndEnvelope:
    def test_viewport_is_emitted_in_lng_lat_order(self) -> None:
        # MapData.center is [lng, lat]; the dialog hands us the
        # already-reprojected coordinates so the translator just
        # passes them through. Pinning order here so a future
        # refactor doesn't silently flip them.
        snap = _snapshot()
        result = translate(snap)
        assert result.data["center"] == [-80.5, 38.2]
        assert result.data["zoom"] == 10.0
        # The camera lives at the top level of MapData, not in a view block.
        assert "view" not in result.data
        assert result.data["bearing"] == 0 and result.data["pitch"] == 0

    def test_envelope_keys_match_portal_map_data_shape(self) -> None:
        # The MapData envelope on the portal carries {version,
        # basemap, center, zoom, bearing, pitch, layers}. We always emit version=1 and an
        # empty basemap (the portal's default basemap kicks in when
        # the string is empty), so re-publishing doesn't fight the
        # user's portal-level basemap default.
        result = translate(_snapshot())
        assert result.data["version"] == 1
        assert result.data["basemap"] == ""
        assert "layers" in result.data
        assert "center" in result.data and "zoom" in result.data

    def test_empty_project_still_produces_valid_envelope(self) -> None:
        # An empty map is a legitimate starting point: the user can
        # publish first, add layers from the portal UI later. The
        # translator should not raise.
        result = translate(_snapshot())
        assert isinstance(result, MapTranslation)
        assert result.data["layers"] == []
        assert result.skipped == []


class TestProviderCaseInsensitivity:
    @pytest.mark.parametrize("provider", ["OAPIF", "oapif", "OApif"])
    def test_oapif_provider_match_is_case_insensitive(self, provider: str) -> None:
        # QGIS provider strings vary by version: older builds emit
        # 'OAPIF', some scripts produce 'oapif'. The recognizer
        # normalizes to upper() so we don't drop layers over casing.
        snap = _snapshot(
            CanvasLayer(
                name="Parcels",
                source_uri=oapif_uri(PORTAL, "a"),
                provider=provider,
                visible=True,
            )
        )
        assert len(translate(snap).data["layers"]) == 1

    @pytest.mark.parametrize("provider", ["vectortile", "VectorTile", "VECTORTILE"])
    def test_vectortile_provider_match_is_case_insensitive(self, provider: str) -> None:
        snap = _snapshot(
            CanvasLayer(
                name="Tiles",
                source_uri=vector_tile_uri(PORTAL, "a"),
                provider=provider,
                visible=True,
            )
        )
        assert len(translate(snap).data["layers"]) == 1

    def test_xyzvectortiles_provider_is_treated_like_vectortile(self) -> None:
        # QGIS 4 reports the provider as `xyzvectortiles` (the
        # XYZ-template variant of the vector-tile provider), which
        # is what our plugin emits via vector_tile_uri. Both
        # provider names need to round-trip to a data-layer source.
        snap = _snapshot(
            CanvasLayer(
                name="Parcels MVT",
                source_uri=vector_tile_uri(PORTAL, "abc__roads"),
                provider="xyzvectortiles",
                visible=True,
            )
        )
        source = translate(snap).data["layers"][0]["source"]
        assert source["kind"] == "data-layer"
        assert source["itemId"] == "abc"
        assert source["layerKey"] == "roads"


class TestPortalSourcedExternalLayers:
    """Recognition of layers whose source URL points at an
    external service but whose origin is a portal item (basemap,
    connected service). The publish dialog hands ``translate`` a
    PortalIndex that lets the translator backref.
    """

    def test_arcgismapserver_with_portal_service_backref(self) -> None:
        # ArcGIS REST MapServer layer added via the portal's
        # connected-service item: the URI is the EXTERNAL upstream
        # URL, but the portal item id is recoverable through the
        # services_by_url lookup.
        service_root = "https://services.example/arcgis/rest/services/X/MapServer"
        snap = _snapshot(
            CanvasLayer(
                name="Counties",
                source_uri=f"url='{service_root}' crs='EPSG:3857' layers='show:0'",
                provider="arcgismapserver",
                visible=True,
            )
        )
        index = PortalIndex(
            services_by_url={
                service_root: PortalServiceRef(
                    item_id="svc-uuid", service_type="MapServer"
                )
            }
        )
        source = translate(snap, portal_index=index).data["layers"][0]["source"]
        assert source["kind"] == "arcgis-rest"
        assert source["url"] == service_root
        assert source["layerId"] == 0
        assert source["serviceType"] == "MapServer"
        assert source["sourceItemId"] == "svc-uuid"

    def test_arcgisfeatureserver_with_portal_service_backref(self) -> None:
        service_root = "https://services.example/arcgis/rest/services/Y/FeatureServer"
        snap = _snapshot(
            CanvasLayer(
                name="Roads",
                source_uri=f"url='{service_root}/3' crs='EPSG:3857'",
                provider="arcgisfeatureserver",
                visible=True,
            )
        )
        index = PortalIndex(
            services_by_url={
                service_root: PortalServiceRef(
                    item_id="fs-uuid", service_type="FeatureServer"
                )
            }
        )
        source = translate(snap, portal_index=index).data["layers"][0]["source"]
        assert source["kind"] == "arcgis-rest"
        assert source["url"] == service_root
        assert source["layerId"] == 3
        assert source["serviceType"] == "FeatureServer"
        assert source["sourceItemId"] == "fs-uuid"

    def test_arcgis_without_portal_match_still_resolves_url_only(self) -> None:
        # When the index has no match (user pasted a raw URL or
        # signed into the wrong portal), we still emit the
        # arcgis-rest source -- just without the sourceItemId
        # back-ref. The user can re-publish later once the service
        # is added to the portal.
        snap = _snapshot(
            CanvasLayer(
                name="External",
                source_uri="url='https://other.example/MapServer' crs='EPSG:3857' layers='show:0'",
                provider="arcgismapserver",
                visible=True,
            )
        )
        source = translate(snap).data["layers"][0]["source"]
        assert source["kind"] == "arcgis-rest"
        assert "sourceItemId" not in source

    def test_wms_basemap_with_portal_match_sets_mapdata_basemap(self) -> None:
        # Portal basemaps don't go in MapData.layers; they set the
        # top-level MapData.basemap field. A WMS XYZ layer whose
        # tileUrl matches a portal basemap should pull out of the
        # layers list and become the basemap.
        tile_url = "https://basemaps.example/{z}/{x}/{y}.png"
        snap = _snapshot(
            _oapif_layer("data", "Parcels"),  # one real layer
            CanvasLayer(
                name="Light Basemap",
                source_uri=(
                    f"type=xyz&url={tile_url.replace('/', '%2F').replace(':', '%3A').replace('{', '%7B').replace('}', '%7D')}"
                    "&zmin=0&zmax=22"
                ),
                provider="wms",
                visible=True,
            ),
        )
        index = PortalIndex(basemaps_by_tile_url={tile_url: "bm-uuid"})
        result = translate(snap, portal_index=index)
        assert result.data["basemap"] == "bm-uuid"
        # The basemap doesn't appear in layers -- only the parcels do.
        assert len(result.data["layers"]) == 1
        assert result.data["layers"][0]["title"] == "Parcels"

    def test_wms_xyz_without_portal_match_is_skipped(self) -> None:
        snap = _snapshot(
            CanvasLayer(
                name="Foreign Basemap",
                source_uri="type=xyz&url=https%3A%2F%2Felsewhere%2F%7Bz%7D%2F%7Bx%7D%2F%7By%7D.png",
                provider="wms",
                visible=True,
            )
        )
        result = translate(snap)
        assert result.data["basemap"] == ""
        assert result.data["layers"] == []
        assert len(result.skipped) == 1


def test_a_scale_range_with_no_usable_latitude_is_no_limit() -> None:
    lyr = CanvasLayer(
        name="A",
        source_uri=_oapif_layer("abc-123", "A").source_uri,
        provider="OAPIF",
        visible=True,
        max_scale=1000.0,
    )
    snap = ProjectSnapshot(title="t", layers=[lyr], viewport=CanvasViewport(0.0, 1e6, 3.0))
    assert translate(snap).data["layers"][0]["scale"]["maxZoom"] is None


class TestPublishSummary:
    def test_one_short_line(self) -> None:
        assert publish_summary(3) == "3 layers will be in the map."
        assert publish_summary(1, basemap=True) == "1 layer will be in the map (plus a basemap)."
        assert publish_summary(2, unticked=1, not_on_portal=2) == (
            "2 layers will be in the map. 1 left out by you. 2 are not on the portal."
        )
        assert publish_summary(0, not_on_portal=1).endswith("1 is not on the portal.")


class TestLayersNeedingALook:
    def test_counts_only_included_layers_flagged_by_the_snapshot(self) -> None:
        from dataclasses import replace

        a = _oapif_layer("11111111-1111-1111-1111-111111111111", "A")
        b = replace(_oapif_layer("22222222-2222-2222-2222-222222222222", "B"),
                    look_unconverted=True)
        result = translate(_snapshot(a, b))
        assert result.needs_look == 1
        assert translate(_snapshot(a)).needs_look == 0
