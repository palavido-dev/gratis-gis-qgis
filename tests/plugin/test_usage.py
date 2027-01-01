# SPDX-License-Identifier: AGPL-3.0-or-later
"""What uses a layer or map, in the words the ArcGIS Pro add-in uses."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from gratisgis_client.errors import PortalError
from gratisgis_qgis.usage import Usage, fetch_usage, usage_text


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


class TestUsageText:
    def test_lists_what_uses_it_sorted(self) -> None:
        u = Usage(dependents=[{"type": "map", "title": "b"}, {"type": "dashboard", "title": "A"}])
        text = usage_text("Parcels", u)
        assert text.index("Dashboard: A") < text.index("Map: b") and "Used by (2)" in text

    def test_nothing_found_says_what_it_cannot_see(self) -> None:
        assert usage_text("Parcels", Usage()) == (
            'No item you can open uses "Parcels". Items you cannot open may still use it.'
        )

    def test_a_failed_lookup_never_says_none(self) -> None:
        text = usage_text("Parcels", Usage(dependents_error="offline"))
        assert "could not be checked: offline" in text and "No item" not in text

    def test_collections_wording_matches_pro(self) -> None:
        one = usage_text("M", Usage(is_map=True, collections=["Pumps"], collection_count=1))
        assert "1 data collection follows this map: Pumps. Changes to its layers reach crews in the field." in one
        many = usage_text("M", Usage(is_map=True, collections=["A", "B"], collection_count=2))
        assert "2 data collections follow this map" in many
        none = usage_text("M", Usage(is_map=True))
        assert "No data collection you can see follows this map." in none
        bad = usage_text("M", Usage(is_map=True, collections_error="403"))
        assert "Data collections that use this map could not be checked: 403." in bad


class TestReviewFixes:
    def test_a_viewer_who_may_not_ask_about_collections_sees_no_failure(self) -> None:
        u = fetch_usage(_client([], PortalError("Forbidden", status=403)), "m", "map", _err)
        assert u.collections_hidden and u.collections_error is None
        assert "could not be checked" not in usage_text("M", u)

    def test_no_double_full_stop(self) -> None:
        text = usage_text("M", Usage(dependents_error="Offline.", is_map=True, collections_error="403."))
        assert ".." not in text

    def test_unlisted_types_read_plainly(self) -> None:
        text = usage_text("M", Usage(dependents=[{"type": "derived_layer", "title": "x"}]))
        assert "Derived layer: x" in text
