# SPDX-License-Identifier: AGPL-3.0-or-later
"""Updating a published map: what is kept, added and taken out."""
from __future__ import annotations

from typing import Any

import pytest

from gratisgis_qgis.publish.map_update import (
    MapMerge,
    collections_question,
    collections_unchecked,
    merge_map,
    removal_candidates,
    stored_layers,
)


def _entry(eid: str, item: str, title: str, mark: bool = False, **extra: Any) -> dict[str, Any]:
    return {
        "id": eid,
        "title": title,
        "source": {"kind": "data-layer", "itemId": item, "layerKey": "l"},
        "interactions": {"editingEnabled": mark, "selectable": True},
        **extra,
    }


STORED = {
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
        assert kept["style"] == {"color": "#ff0000"} and kept["interactions"]["editingEnabled"] is True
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

    def test_collections_wording(self) -> None:
        one = collections_question(1, ["Pumps"])
        assert one.startswith("1 data collection follows this map: Pumps.")
        assert one.endswith("Update the map?")
        assert "(and more" in collections_question(12, ["a", "b"])
        assert collections_unchecked("offline.") == (
            "Data collections that use this map could not be checked (offline), so nothing was changed."
        )
