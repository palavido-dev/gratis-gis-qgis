# SPDX-License-Identifier: AGPL-3.0-or-later
"""Portal symbology to QGIS style entries, and QGIS renderers back.

The QGIS-object half runs in the smoke test against real bindings;
what is asserted here is the mapping itself: which colors land where,
which filters get generated, and the shape of what publish writes,
because a wrong filter or a swapped color draws a WRONG map rather
than an error.
"""
from __future__ import annotations

from typing import Any

from gratisgis_qgis.symbology import (
    MAX_CATEGORIES,
    StyleEntry,
    color_text,
    parse_color,
    tile_style_entries,
)


class TestParseColor:
    def test_the_two_spellings_the_portal_writes(self) -> None:
        assert parse_color("#5c6b58") == (0x5C, 0x6B, 0x58, 255)
        assert parse_color("rgba(214, 83, 126, 0.5)") == (214, 83, 126, 128)
        assert parse_color("rgb(1, 2, 3)") == (1, 2, 3, 255)
        assert parse_color("#abc") == (0xAA, 0xBB, 0xCC, 255)

    def test_garbage_is_none_not_black(self) -> None:
        """None lets the caller keep QGIS defaults; black would paint
        a confident wrong answer."""
        for bad in ("", "red", "#12345", "rgba(1,2)", None, 7):
            assert parse_color(bad) is None

    def test_color_text_round_trips(self) -> None:
        assert color_text((92, 107, 88, 255)) == "#5c6b58"
        assert parse_color(color_text((214, 83, 126, 128))) == (214, 83, 126, 128)


def _style() -> dict[str, Any]:
    return {
        "point": {"color": "#d4537e", "radius": 6,
                  "strokeColor": "#ffffff", "strokeWidth": 1},
        "line": {"color": "#185fa5", "width": 2},
        "polygon": {"fillColor": "#639922", "fillOpacity": 0.4,
                    "strokeColor": "#27500a", "strokeWidth": 1.5},
    }


class TestSimpleEntries:
    def test_one_entry_per_geometry_with_the_base_colors(self) -> None:
        entries = tile_style_entries(_style(), {"kind": "simple"})
        assert all(isinstance(e, StyleEntry) for e in entries)
        by_geometry = {e.geometry: e for e in entries}
        assert set(by_geometry) == {"polygon", "line", "point"}
        assert by_geometry["line"].stroke == (0x18, 0x5F, 0xA5, 255)
        assert by_geometry["point"].fill == (0xD4, 0x53, 0x7E, 255)
        assert by_geometry["point"].point_radius == 6.0

    def test_fill_opacity_lands_in_the_alpha_channel(self) -> None:
        entries = tile_style_entries(_style(), None)
        polygon = next(e for e in entries if e.geometry == "polygon")
        assert polygon.fill is not None
        assert polygon.fill[3] == round(0.4 * 255)

    def test_no_style_still_yields_base_entries(self) -> None:
        """A layer without style must draw in defaults, not vanish."""
        entries = tile_style_entries(None, None)
        assert {e.geometry for e in entries} == {"polygon", "line", "point"}
        assert all(e.filter == "" for e in entries)


class TestUniqueValues:
    def _renderer(self) -> dict[str, Any]:
        return {
            "kind": "unique-values",
            "field": "class",
            "categories": [
                {"value": "residential", "color": "#7f77dd"},
                {"value": "it's odd", "color": "#1d9e75"},
            ],
        }

    def test_each_category_filters_on_its_value(self) -> None:
        entries = tile_style_entries(_style(), self._renderer())
        filters = {e.filter for e in entries if e.filter}
        assert '"class" = \'residential\'' in filters
        assert '"class" = \'it\'\'s odd\'' in filters, (
            "a quote in a value must be escaped, not a broken expression"
        )

    def test_the_category_color_replaces_the_main_color_only(self) -> None:
        """Fill for polygons, stroke for lines; outlines stay from the
        base style, matching how the portal canvas composes them."""
        entries = tile_style_entries(_style(), self._renderer())
        cat_polygon = next(
            e for e in entries if e.geometry == "polygon" and "residential" in e.filter
        )
        assert cat_polygon.fill is not None
        assert cat_polygon.fill[:3] == (0x7F, 0x77, 0xDD)
        assert cat_polygon.stroke == (0x27, 0x50, 0x0A, 255)
        cat_line = next(
            e for e in entries if e.geometry == "line" and "residential" in e.filter
        )
        assert cat_line.stroke is not None
        assert cat_line.stroke[:3] == (0x7F, 0x77, 0xDD)

    def test_the_catch_all_base_entries_come_last(self) -> None:
        """QGIS draws every matching entry; the unfiltered base rows
        are the portal's own fallback for uncategorised features."""
        entries = tile_style_entries(_style(), self._renderer())
        assert [e.filter for e in entries[-3:]] == ["", "", ""]

    def test_category_count_is_capped(self) -> None:
        renderer = {
            "kind": "unique-values",
            "field": "f",
            "categories": [
                {"value": str(i), "color": "#111111"} for i in range(500)
            ],
        }
        entries = tile_style_entries(None, renderer)
        filtered = [e for e in entries if e.filter]
        assert len(filtered) == MAX_CATEGORIES * 3


class TestClassBreaks:
    def test_stops_become_range_filters_with_open_ends(self) -> None:
        renderer = {
            "kind": "class-breaks",
            "field": "acres",
            "stops": [10, 100],
            "colors": ["#111111", "#222222", "#333333"],
        }
        entries = tile_style_entries(_style(), renderer)
        filters = [e.filter for e in entries if e.geometry == "polygon" and e.filter]
        assert filters == [
            '"acres" < 10',
            '"acres" >= 10 AND "acres" < 100',
            '"acres" >= 100',
        ]

    def test_a_malformed_break_set_falls_back_to_base_styling(self) -> None:
        """colors must be exactly stops+1; anything else is a schema
        violation better drawn plainly than guessed at."""
        renderer = {
            "kind": "class-breaks", "field": "acres",
            "stops": [10], "colors": ["#111111"],
        }
        entries = tile_style_entries(_style(), renderer)
        assert all(e.filter == "" for e in entries)


class _Color:
    def __init__(self, r: int, g: int, b: int, a: int = 255) -> None:
        self._v = (r, g, b, a)

    def red(self) -> int: return self._v[0]
    def green(self) -> int: return self._v[1]
    def blue(self) -> int: return self._v[2]
    def alpha(self) -> int: return self._v[3]


class _Buffer:
    def __init__(self, on: bool) -> None:
        self._on = on

    def enabled(self) -> bool: return self._on
    def size(self) -> float: return 1.0
    def color(self) -> _Color: return _Color(255, 255, 255)


class _Format:
    def __init__(self, halo: bool = True) -> None:
        self._halo = halo

    def size(self) -> float: return 12.0
    def color(self) -> _Color: return _Color(0, 0, 0)
    def buffer(self) -> _Buffer: return _Buffer(self._halo)


class _Settings:
    def __init__(self, field: str = "name", expression: bool = False) -> None:
        self.fieldName = field
        self.isExpression = expression
        self.scaleVisibility = True
        self.minimumScale = 5000.0
        self.maximumScale = 100.0

    def format(self) -> _Format: return _Format()


class _Labeling:
    def __init__(self, settings: _Settings, kind: str = "simple") -> None:
        self._s = settings
        self._k = kind

    def type(self) -> str: return self._k
    def settings(self) -> _Settings: return self._s


class _LabelLayer:
    def __init__(self, labeling: _Labeling | None, enabled: bool = True) -> None:
        self._l = labeling
        self._e = enabled

    def labelsEnabled(self) -> bool: return self._e
    def labeling(self) -> _Labeling | None: return self._l
    def hasScaleBasedVisibility(self) -> bool: return True
    def minimumScale(self) -> float: return 50000.0
    def maximumScale(self) -> float: return 1000.0


class TestCaptureLabelsAndScale:
    def test_a_simple_field_label_is_carried(self) -> None:
        from gratisgis_qgis.symbology import capture_layer_labels

        out = capture_layer_labels(_LabelLayer(_Labeling(_Settings("name"))))
        assert out is not None
        assert out["enabled"] is True
        assert out["template"] == "{{name}}"
        assert out["size"] == 16.0  # 12 pt at 96 dpi
        assert out["color"] == "#000000"
        assert out["haloColor"] == "#ffffff"
        assert out["haloWidth"] == 3.8  # 1 mm, the buffer default unit

    def test_an_expression_label_is_left_out(self) -> None:
        from gratisgis_qgis.symbology import capture_layer_labels

        layer = _LabelLayer(_Labeling(_Settings("upper(name)", expression=True)))
        assert capture_layer_labels(layer) is None

    def test_rule_based_labels_are_left_out(self) -> None:
        from gratisgis_qgis.symbology import capture_layer_labels

        assert capture_layer_labels(_LabelLayer(_Labeling(_Settings(), "rule-based"))) is None

    def test_labels_switched_off_or_missing_are_left_out(self) -> None:
        from gratisgis_qgis.symbology import capture_layer_labels

        assert capture_layer_labels(_LabelLayer(_Labeling(_Settings()), enabled=False)) is None
        assert capture_layer_labels(_LabelLayer(None)) is None
        assert capture_layer_labels(object()) is None

    def test_scale_ranges(self) -> None:
        from gratisgis_qgis.symbology import capture_scale_ranges

        assert capture_scale_ranges(_LabelLayer(_Labeling(_Settings()))) == (
            50000.0, 1000.0, 5000.0, 100.0,
        )
        assert capture_scale_ranges(object()) == (0.0, 0.0, 0.0, 0.0)


class _UnitBuffer(_Buffer):
    def __init__(self, unit: int) -> None:
        super().__init__(True)
        self._u = unit

    def size(self) -> float: return 2.0
    def sizeUnit(self) -> int: return self._u


class _UnitFormat(_Format):
    def __init__(self, text_unit: int, halo_unit: int) -> None:
        super().__init__()
        self._tu = text_unit
        self._hu = halo_unit

    def sizeUnit(self) -> int: return self._tu
    def buffer(self) -> _UnitBuffer: return _UnitBuffer(self._hu)  # type: ignore[override]


class TestLabelUnits:
    def _out(self, text_unit: int, halo_unit: int) -> dict[str, Any] | None:
        from gratisgis_qgis.symbology import capture_layer_labels

        settings = _Settings()
        settings.format = lambda: _UnitFormat(text_unit, halo_unit)  # type: ignore[method-assign]
        return capture_layer_labels(_LabelLayer(_Labeling(settings)))

    def test_points_millimetres_and_pixels(self) -> None:
        out = self._out(4, 0)  # text in points, halo in mm
        assert out is not None
        assert out["size"] == 16.0 and out["haloWidth"] == 7.6
        out = self._out(2, 2)  # both pixels
        assert out is not None
        assert out["size"] == 12.0 and out["haloWidth"] == 2.0

    def test_map_units_keep_the_portal_default(self) -> None:
        out = self._out(1, 1)  # map units
        assert out is not None
        assert "size" not in out and "haloWidth" not in out
