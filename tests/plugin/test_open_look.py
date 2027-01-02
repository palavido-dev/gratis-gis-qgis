# SPDX-License-Identifier: AGPL-3.0-or-later
"""What opening a portal map takes over: filter, zoom limits, colors."""
from __future__ import annotations

from typing import Any

from gratisgis_qgis.open_look import (
    filter_expression,
    gap_line,
    not_converted,
    zoom_limits,
)
from gratisgis_qgis.open_map import (
    PlannedLayer,
    left_in_portal_lines,
    left_in_portal_names,
    plan_map_open,
    scale_for_zoom,
)
from gratisgis_qgis.symbology import tile_style_entries


def _filter(combinator: str, *clauses: tuple[str, str, str]) -> dict[str, Any]:
    return {
        "combinator": combinator,
        "clauses": [{"field": f, "op": o, "value": v} for f, o, v in clauses],
    }


class TestFilterExpression:
    def test_no_filter_is_fine(self) -> None:
        assert filter_expression(None) == ("", True)
        assert filter_expression({"combinator": "all", "clauses": []}) == ("", True)

    def test_all_and_any(self) -> None:
        both = _filter("all", ("zone", "==", "R1"), ("acres", ">=", "2.5"))
        assert filter_expression(both) == ("(\"zone\" = 'R1') AND (\"acres\" >= 2.5)", True)
        either = _filter("any", ("zone", "!=", "R1"), ("owner", "is-null", ""))
        assert filter_expression(either) == (
            "((\"zone\" IS NULL OR \"zone\" <> 'R1')) OR (\"owner\" IS NULL)",
            True,
        )

    def test_text_operators_and_quotes(self) -> None:
        text, ok = filter_expression(_filter("all", ("name", "contains", "O'Neil")))
        assert ok
        assert text == "(strpos(lower(\"name\"), lower('O''Neil')) > 0)"
        nope, _ = filter_expression(_filter("all", ("name", "not-contains", "x")))
        assert nope == "((\"name\" IS NULL OR strpos(lower(\"name\"), lower('x')) = 0))"

    def test_a_clause_qgis_cannot_express_leaves_it_unfiltered(self) -> None:
        picked = _filter("all", ("zone", "==", "R1"), ("_global_id", "in", "a,b"))
        assert filter_expression(picked) == ("", False)
        assert filter_expression(_filter("any", ("zone", "between", "1"))) == ("", False)
        # Accent-blind matching has no QGIS expression.
        assert filter_expression(_filter("all", ("n", "equals-loose", "Sao"))) == ("", False)

    def test_a_clause_with_no_field_is_skipped_like_the_portal_does(self) -> None:
        text, ok = filter_expression(_filter("all", ("", "==", "x"), ("zone", "==", "R1")))
        assert (text, ok) == ("(\"zone\" = 'R1')", True)
        assert filter_expression(_filter("all", ("", "==", "x"))) == ("", True)

    def test_a_day_compares_days_only(self) -> None:
        text, ok = filter_expression(_filter("all", ("built", ">", "2026-01-01")))
        assert ok
        assert "left(to_string(\"built\"), 10)" in text
        assert text.endswith("> '2026-01-01')")
        # Not a real day, so it stays the plain comparison.
        plain, _ = filter_expression(_filter("all", ("n", ">", "2026-13-45")))
        assert "left(" not in plain


class TestZoomLimits:
    def test_reads_numbers_only(self) -> None:
        assert zoom_limits({"minZoom": 10, "maxZoom": None}) == (10.0, None)
        assert zoom_limits({"minZoom": True}) == (None, None)
        assert zoom_limits(None) == (None, None)


class TestGroupZoomLimits:
    def test_the_tightest_group_limits_win(self) -> None:
        from gratisgis_qgis.open_look import effective_zoom_limits

        layers = {
            "g1": {"id": "g1", "source": {"kind": "group"}, "groupId": "g0",
                   "scale": {"minZoom": 6, "maxZoom": 18}},
            "g0": {"id": "g0", "source": {"kind": "group"},
                   "scale": {"minZoom": 8, "maxZoom": None}},
        }
        leaf = {"id": "a", "groupId": "g1", "scale": {"minZoom": 4, "maxZoom": 20}}
        assert effective_zoom_limits(leaf, layers) == (8.0, 18.0)
        assert effective_zoom_limits({"id": "b"}, layers) == (None, None)


class TestNotConverted:
    def test_names_only_what_the_layer_really_has(self) -> None:
        assert not_converted({}) == []
        entry = {
            "labels": {"enabled": True},
            "popup": {"enabled": False},
            "timeFilter": {"field": "d"},
            "scaledSymbology": [{"minZoom": 3}],
            "expressions": [{"name": "x"}],
            "renderer": {"kind": "heat"},
        }
        assert not_converted(entry, filter_ok=False) == [
            "a filter", "labels", "a time filter", "looks by zoom",
            "calculated fields", "its colors",
        ]

    def test_line_wording(self) -> None:
        assert gap_line("Parcels", ["labels"]) == "Parcels: labels stay in the portal."
        assert gap_line("P", ["a filter"]) == "P: a filter stays in the portal."
        assert gap_line("P", ["labels", "pop-ups"]) == "P: labels and pop-ups stay in the portal."


class TestTimeBinsAndFilterEntries:
    def test_time_bins_become_ordered_ranges(self) -> None:
        renderer = {
            "kind": "time-bins",
            "field": "built",
            "boundaries": ["2000-01-01T00:00:00Z", "2020-01-01T00:00:00Z"],
            "bins": [{"color": "#ff0000"}, {"color": "#00ff00", "label": "Mid"},
                     {"color": "#0000ff"}],
            "defaultColor": "#888888",
        }
        entries = tile_style_entries(None, renderer)
        polygons = [e for e in entries if e.geometry == "polygon" and e.filter]
        assert [e.label for e in polygons] == ["bin 1", "Mid", "bin 3"]
        assert polygons[0].filter == "\"built\" < '2000-01-01T00:00:00Z'"
        assert polygons[2].filter == "\"built\" >= '2020-01-01T00:00:00Z'"

    def test_the_layer_filter_limits_every_entry(self) -> None:
        renderer = {
            "kind": "unique-values", "field": "z",
            "categories": [{"value": "a", "color": "#ff0000"}],
        }
        entries = tile_style_entries(None, renderer, "\"x\" > 1")
        assert all(e.filter.startswith("(\"x\" > 1)") for e in entries)
        base = [e for e in entries if e.label == ""]
        assert {e.filter for e in base} == {"(\"x\" > 1)"}
        assert any("\"z\" = 'a'" in e.filter for e in entries)


class TestPlanCarriesTheLook:
    def _plan(self, entry: dict[str, Any]) -> Any:
        layer = {
            "id": "a", "title": "Parcels",
            "source": {"kind": "arcgis-rest", "url": "https://x/rest/FeatureServer",
                       "layerId": 0, "serviceType": "FeatureServer"},
            **entry,
        }
        return plan_map_open(
            "M", {"center": [0, 0], "zoom": 5, "layers": [layer]}, {},
            portal_url="https://p", layer_authcfg_id="",
        )

    def test_filter_scale_and_gaps_reach_the_layer(self) -> None:
        plan = self._plan({
            "filter": _filter("all", ("zone", "==", "R1")),
            "scale": {"minZoom": 8, "maxZoom": 16},
            "labels": {"enabled": True},
        })
        layer = plan.layers[0]
        assert layer.layer_filter == "(\"zone\" = 'R1')"
        assert layer.min_scale == scale_for_zoom(8, 0.0)
        assert layer.max_scale == scale_for_zoom(16, 0.0)
        assert layer.left_in_portal == ("labels",)
        assert left_in_portal_names(plan) == ["labels"]
        assert left_in_portal_lines(plan) == ["Parcels: labels stay in the portal."]

    def test_no_limits_means_zero(self) -> None:
        layer = self._plan({"scale": {"minZoom": None, "maxZoom": None}}).layers[0]
        assert isinstance(layer, PlannedLayer)
        assert (layer.min_scale, layer.max_scale, layer.layer_filter) == (0.0, 0.0, "")
        assert layer.left_in_portal == ()
