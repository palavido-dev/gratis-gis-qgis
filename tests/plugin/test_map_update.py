# SPDX-License-Identifier: AGPL-3.0-or-later
"""Updating a published map: what is kept, added and taken out."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from gratisgis_client.errors import PortalError
from gratisgis_qgis.publish.map_update import (
    MapMerge,
    UpdateReading,
    UpdateRefused,
    collections_unchecked,
    merge_map,
    preview_lines,
    preview_warning,
    read_for_update,
    removal_candidates,
    same_source,
    stored_layers,
    write_update,
)


def _entry(eid: str, item: str, title: str, mark: bool = False, **extra: Any) -> dict[str, Any]:
    return {
        "id": eid,
        "title": title,
        "source": {"kind": "data-layer", "itemId": item, "layerKey": "l"},
        "interactions": {"editingEnabled": mark, "selectable": True},
        **extra,
    }


STORED: dict[str, Any] = {
    "center": [1, 2],
    "zoom": 9,
    "basemap": "streets",
    "layers": [
        _entry("s1", "A", "Parcels", mark=True, style={"color": "#ff0000"}),
        _entry("s2", "B", "Roads"),
    ],
}


class TestMerge:
    def test_a_layer_still_in_the_project_is_kept_exactly_as_stored(self) -> None:
        project = {"layers": [_entry("qgis-0-parcels", "A", "Parcels", style={"color": "#00ff00"})]}
        m = merge_map(STORED, project)
        kept = next(e for e in m.data["layers"] if e["id"] == "s1")
        assert kept == STORED["layers"][0]
        assert kept["style"] == {"color": "#ff0000"}
        assert kept["interactions"]["editingEnabled"] is True
        assert m.kept == ["Parcels"]

    def test_new_layers_go_on_top_with_the_mark_off(self) -> None:
        project = {"layers": [_entry("n", "C", "Hydrants", mark=True), _entry("x", "A", "Parcels")]}
        m = merge_map(STORED, project)
        assert [e["id"] for e in m.data["layers"]] == ["n", "s1", "s2"]
        assert m.data["layers"][0]["interactions"]["editingEnabled"] is False
        assert m.added == ["Hydrants"]

    def test_nothing_is_taken_out_unless_asked(self) -> None:
        m = merge_map(STORED, {"layers": [_entry("x", "A", "Parcels")]})
        assert [e["id"] for e in m.data["layers"]] == ["s1", "s2"]
        assert m.left_in_place == ["Roads"] and m.removed == []

    def test_taking_out_a_marked_layer_is_named(self) -> None:
        m = merge_map(STORED, {"layers": [_entry("x", "B", "Roads")]}, remove_missing=True)
        assert [e["id"] for e in m.data["layers"]] == ["s2"]
        assert m.removed == ["Parcels"] and m.marks_lost == ["Parcels"]

    def test_other_settings_and_the_input_are_untouched(self) -> None:
        before = repr(STORED)
        m = merge_map(STORED, {"layers": []})
        assert m.data["center"] == [1, 2] and m.data["basemap"] == "streets"
        assert repr(STORED) == before

    def test_two_project_layers_from_one_source_match_once_each(self) -> None:
        stored = {"layers": [_entry("s1", "A", "One")]}
        m = merge_map(stored, {"layers": [_entry("a", "A", "X"), _entry("b", "A", "Y")]})
        assert m.kept == ["One"] and m.added == ["Y"]

    def test_a_map_without_a_layer_list_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no layer list"):
            merge_map({"center": [0, 0]}, {"layers": []})
        assert stored_layers({}) is None


class TestCandidatesAndText:
    def test_removal_candidates_are_the_layers_no_longer_in_the_project(self) -> None:
        out = removal_candidates(STORED, {"layers": [_entry("x", "A", "Parcels")]})
        assert [e["id"] for e in out] == ["s2"]

    def test_report_lines_use_the_pro_words(self) -> None:
        m = MapMerge(
            data={}, kept=["A"], added=["B"], removed=["C"], marks_lost=["C"], left_in_place=["D"]
        )
        text = "\n".join(m.report())
        assert "Kept as they are on the portal (styling, pop-ups, field marks): A." in text
        assert "Added at the top (not marked for field work): B." in text
        assert "Taken out: C." in text and "These had a field mark, so crews lose them: C." in text
        assert "so left in place: D." in text and "Restyling in QGIS does not change it." in text

    def test_unchecked_wording(self) -> None:
        assert collections_unchecked("offline.") == (
            "Data collections that use this map could not be checked (offline), so nothing was changed."
        )

    def test_preview_words_match_pro(self) -> None:
        m = MapMerge(data={}, added=["Hydrants", "Valves"], kept=["a", "b"], left_in_place=["c"])
        assert preview_lines(m) == [
            "Adds 2 layers: Hydrants, Valves",
            "3 layers stay as they are",
            "Styling on the portal won't change.",
        ]
        none = MapMerge(data={}, kept=["a"])
        assert preview_lines(none)[:2] == ["Nothing new to add", "1 layer stays as it is"]
        many = MapMerge(data={}, added=["a", "b", "c", "d", "e"])
        assert preview_lines(many)[0] == "Adds 5 layers: a, b, c and 2 more"
        assert "Takes out 1 layer: x" in preview_lines(MapMerge(data={}, removed=["x"]))

    def test_preview_warning_only_when_collections_follow_and_layers_are_added(self) -> None:
        assert preview_warning(2) == (
            "2 data collections follow this map. Crews can't collect on new layers "
            "until you turn editing on for them in the portal map."
        )
        assert preview_warning(1).startswith("1 data collection follows this map.")
        assert preview_warning(0) == "" and preview_warning(2, adding=False) == ""


def _client(body: Any, use: Any = None, update: Any = None) -> SimpleNamespace:
    def collection_use(_i: str) -> Any:
        if isinstance(use, Exception):
            raise use
        return use if use is not None else {"count": 0, "collections": []}

    def do_update(_i: str, **kw: Any) -> None:
        if isinstance(update, Exception):
            raise update
        writes.append(kw)

    writes: list[dict[str, Any]] = []
    client = SimpleNamespace(
        items=SimpleNamespace(
            get_raw=lambda _i: body, collection_use=collection_use, update=do_update
        )
    )
    client.writes = writes  # type: ignore[attr-defined]
    return client


_BODY = {"title": "Crew map", "updatedAt": "2027-01-01T10:00:00.123Z", "data": STORED}


class TestReadAndWrite:
    def test_reads_the_map_its_time_and_who_follows_it(self) -> None:
        use = {"count": 2, "collections": [{"id": "a", "title": "Pumps"}]}
        r = read_for_update(_client(_BODY, use), "m")
        assert isinstance(r, UpdateReading)
        assert r.updated_at == "2027-01-01T10:00:00.123Z"
        assert (r.collection_count, r.collection_titles) == (2, ["Pumps"])

    def test_stops_when_the_collection_lookup_fails(self) -> None:
        with pytest.raises(UpdateRefused, match="could not be checked"):
            read_for_update(_client(_BODY, RuntimeError("403 forbidden")), "m")

    def test_stops_without_a_layer_list_or_an_updated_time(self) -> None:
        with pytest.raises(UpdateRefused, match="no layer list"):
            read_for_update(_client({"updatedAt": "x", "data": {}}), "m")
        with pytest.raises(UpdateRefused, match="did not say when"):
            read_for_update(_client({"data": STORED}), "m")

    def test_write_sends_the_time_it_read(self) -> None:
        c = _client(_BODY)
        write_update(c, "m", {"layers": []}, "T")
        assert c.writes == [{"data": {"layers": []}, "expected_updated_at": "T"}]  # type: ignore[attr-defined]

    def test_a_409_says_the_map_changed_and_nothing_was_written(self) -> None:
        c = _client(_BODY, update=PortalError("conflict", status=409))
        with pytest.raises(UpdateRefused, match="changed on the portal after it was read"):
            write_update(c, "m", {}, "T")

    def test_other_errors_pass_through(self) -> None:
        c = _client(_BODY, update=PortalError("boom", status=500))
        with pytest.raises(PortalError):
            write_update(c, "m", {}, "T")


class TestSourceMatching:
    def test_extra_keys_on_a_stored_tile_source_still_match(self) -> None:
        stored = {"kind": "tile", "itemId": "T", "tileUrl": "https://x/{z}", "bboxWgs84": [1, 2, 3, 4], "maxZoom": 14}
        assert same_source(stored, {"kind": "tile", "itemId": "T", "tileUrl": "https://other"})
        assert not same_source(stored, {"kind": "tile", "itemId": "U"})

    def test_a_data_layer_matches_on_item_and_layer_key_or_the_only_layer(self) -> None:
        a = {"kind": "data-layer", "itemId": "A", "layerKey": "l1", "relate": {"x": 1}}
        assert same_source(a, {"kind": "data-layer", "itemId": "A", "layerKey": "l1"})
        assert same_source(a, {"kind": "data-layer", "itemId": "A"})
        assert not same_source(a, {"kind": "data-layer", "itemId": "A", "layerKey": "l2"})
        assert not same_source(a, {"kind": "tile", "itemId": "A"})

    def test_a_service_matches_on_its_url_and_layer_not_its_extras(self) -> None:
        a = {"kind": "arcgis-rest", "url": "https://h/rest/Svc/MapServer/", "layerId": 2, "sourceItemId": "S"}
        b = {"kind": "arcgis-rest", "url": "HTTPS://h/rest/Svc/MapServer?f=json", "layerId": "2", "serviceType": "MapServer"}
        assert same_source(a, b)
        assert not same_source(a, {**b, "layerId": 3})

    def test_a_stored_layer_with_extra_keys_is_kept_not_duplicated(self) -> None:
        stored = {"layers": [{**_entry("s1", "A", "Parcels"), "source": {"kind": "data-layer", "itemId": "A", "layerKey": "l", "relate": {}}}]}
        project = {"layers": [_entry("qgis-0-parcels", "A", "Parcels")]}
        m = merge_map(stored, project, remove_missing=True)
        assert [e["id"] for e in m.data["layers"]] == ["s1"]
        assert m.added == [] and m.removed == []
        assert removal_candidates(stored, project) == []

    def test_an_added_layer_never_takes_a_stored_entry_id(self) -> None:
        stored = {"layers": [_entry("qgis-0-roads", "B", "Roads", mark=True)]}
        project = {"layers": [_entry("qgis-0-roads", "C", "Other roads")]}
        m = merge_map(stored, project)
        ids = [e["id"] for e in m.data["layers"]]
        assert len(set(ids)) == 2 and ids[1] == "qgis-0-roads"
        assert ids[0] != "qgis-0-roads"

    def test_an_old_portal_gets_a_plain_sentence(self) -> None:
        c = _client(_BODY, update=PortalError("property expectedUpdatedAt should not exist", status=400))
        with pytest.raises(UpdateRefused, match=r"needs version 2\.7\.0"):
            write_update(c, "m", {}, "T")
