# SPDX-License-Identifier: AGPL-3.0-or-later
"""What uses a layer or map, in the words the ArcGIS Pro add-in uses."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from gratisgis_client.errors import PortalError
from gratisgis_qgis.usage import (
    Usage,
    fetch_usage,
    grouped_rows,
    item_page_url,
    row_detail,
    summary_line,
    type_heading,
    updated_word,
    warning_line,
)


def _client(deps: Any = None, use: Any = None) -> SimpleNamespace:
    def dependents(_i: str) -> Any:
        if isinstance(deps, Exception):
            raise deps
        return deps or []

    def collection_use(_i: str) -> Any:
        if isinstance(use, Exception):
            raise use
        return use or {}

    return SimpleNamespace(items=SimpleNamespace(dependents=dependents, collection_use=collection_use))


def _err(exc: BaseException) -> str:
    return str(exc)


class TestFetchUsage:
    def test_a_layer_asks_only_for_dependents(self) -> None:
        u = fetch_usage(_client([{"id": "m", "type": "map", "title": "Roads map"}]), "l", "data_layer", _err)
        assert len(u.dependents) == 1 and not u.is_map

    def test_a_map_also_asks_which_collections_follow_it(self) -> None:
        use = {"count": 2, "collections": [{"id": "a", "title": "Pumps"}, {"id": "b", "title": "Hydrants"}]}
        u = fetch_usage(_client([], use), "m", "map", _err)
        assert u.collections == ["Pumps", "Hydrants"] and u.collection_count == 2

    def test_each_lookup_fails_on_its_own(self) -> None:
        u = fetch_usage(_client(RuntimeError("down"), RuntimeError("503")), "m", "map", _err)
        assert u.dependents_error == "down" and u.collections_error == "503"


def _rows() -> list[dict[str, Any]]:
    return [
        {"id": "2", "type": "map", "title": "valve survey", "access": "private", "updatedAt": "2026-11-20T10:00:00Z"},
        {"id": "1", "type": "map", "title": "Fire hydrants", "access": "org", "updatedAt": "2026-12-03T10:00:00Z"},
        {"id": "3", "type": "data_collection", "title": "Hydrant inspections", "access": "public"},
    ]


class TestWindowWords:
    def test_rows_group_by_kind_and_sort_by_title(self) -> None:
        groups = grouped_rows(Usage(dependents=[*_rows(), {"type": "dashboard", "title": "D"}, {"type": "derived_layer", "title": "x"}]))
        assert [h for h, _r in groups] == ["Maps", "Data collections", "Dashboards", "Other"]
        assert [r["title"] for r in groups[0][1]] == ["Fire hydrants", "valve survey"]

    def test_summary_matches_pro(self) -> None:
        assert summary_line(Usage(dependents=_rows())) == "Used by 2 maps and 1 data collection"
        assert summary_line(Usage()) == "Nothing uses this yet"
        one = [{"type": "map", "title": "a"}]
        assert summary_line(Usage(dependents=one)) == "Used by 1 map"
        three = [*_rows(), {"type": "dashboard", "title": "D"}]
        assert summary_line(Usage(dependents=three)) == "Used by 2 maps, 1 data collection and 1 dashboard"

    def test_a_failed_lookup_never_says_nothing_uses_it(self) -> None:
        bad = Usage(dependents_error="offline")
        assert summary_line(bad) == ""
        assert warning_line(bad) == "What uses this could not be checked (offline)."
        unchecked = Usage(is_map=True, collections_error="503")
        assert summary_line(unchecked) == ""
        assert warning_line(unchecked) == "Data collections that use this map could not be checked (503)."

    def test_the_highlighted_line_is_for_maps_that_collections_follow(self) -> None:
        one = Usage(is_map=True, collection_count=1, collections=["A"])
        assert warning_line(one) == (
            "1 data collection follows this map. Changes to its layers reach crews in the field."
        )
        two = Usage(is_map=True, collection_count=2)
        assert warning_line(two).startswith("2 data collections follow this map.")
        assert warning_line(Usage(is_map=True)) == ""
        assert warning_line(Usage(collection_count=3)) == ""

    def test_a_viewer_who_may_not_ask_about_collections_sees_no_failure(self) -> None:
        u = fetch_usage(_client([], PortalError("Forbidden", status=403)), "m", "map", _err)
        assert u.collections_hidden and u.collections_error is None
        assert warning_line(u) == "" and summary_line(u) == "Nothing uses this yet"

    def test_no_double_full_stop(self) -> None:
        assert ".." not in warning_line(Usage(dependents_error="Offline."))
        assert ".." not in warning_line(Usage(is_map=True, collections_error="403."))

    def test_row_detail_uses_portal_words(self) -> None:
        assert row_detail(_rows()[1]) == "Shared with Your organization \u00b7 Updated Dec 3, 2026"
        assert row_detail(_rows()[2]) == "Shared with Public"
        assert row_detail({}) == "" and updated_word("not a date") == ""

    def test_type_line_and_page_link(self) -> None:
        assert type_heading("data_layer") == "Layer" and type_heading("map") == "Map"
        assert type_heading("derived_layer") == "Derived layer"
        assert item_page_url("https://p.example/", "a b") == "https://p.example/items/a%20b"
