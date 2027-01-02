# SPDX-License-Identifier: AGPL-3.0-or-later
"""The What uses this window shows the lines and links it should."""
from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any, ClassVar

import pytest

from gratisgis_qgis.usage import Usage
from tests.plugin.conftest import install_qgis_stub

_WIDGETS = [
    "QDialog", "QDialogButtonBox", "QFrame", "QHBoxLayout", "QLabel",
    "QScrollArea", "QVBoxLayout", "QWidget",
]


class _Any:
    """A widget stand-in that accepts every call and attribute."""

    def __init__(self, *_a: Any, **_k: Any) -> None:
        pass

    def __getattr__(self, _name: str) -> Any:
        return _Any()

    def __call__(self, *_a: Any, **_k: Any) -> Any:
        return _Any()


class _Label(_Any):
    shown: ClassVar[list[str]] = []
    formats: ClassVar[dict[str, int]] = {}

    def __init__(self, text: str = "") -> None:
        _Label.shown.append(text)
        self._text = text

    def setTextFormat(self, fmt: int) -> None:  # Qt API name
        _Label.formats[self._text] = fmt


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    widgets: dict[str, Any] = {n: type(n, (_Any,), {}) for n in _WIDGETS}
    widgets["QLabel"] = _Label
    widgets["QDialogButtonBox"].StandardButton = SimpleNamespace(Close=1)
    widgets["QFrame"] = SimpleNamespace(Shape=SimpleNamespace(NoFrame=0))
    install_qgis_stub(
        monkeypatch,
        {
            "qgis.PyQt.QtWidgets": widgets,
            "qgis.PyQt.QtCore": {"Qt": SimpleNamespace(TextFormat=SimpleNamespace(RichText=1, PlainText=2))},
        },
    )
    import gratisgis_qgis.ui.usage_dialog as m

    for name, value in widgets.items():
        monkeypatch.setattr(m, name, value)
    monkeypatch.setattr(m, "Qt", SimpleNamespace(TextFormat=SimpleNamespace(RichText=1, PlainText=2)))
    _Label.shown = []
    _Label.formats = {}
    return m


class TestUsageDialog:
    def test_lists_groups_rows_links_and_the_note(self, mod: ModuleType) -> None:
        usage = Usage(
            dependents=[
                {"id": "m1", "type": "map", "title": "Fire hydrants", "access": "org"},
                {"id": "c1", "type": "data_collection", "title": "Inspections"},
            ],
            is_map=True,
            collections=["Inspections"],
            collection_count=1,
        )
        mod.UsageDialog(None, "Water network", "map", usage, "https://p.example")
        text = "\n".join(_Label.shown)
        assert "Water network" in text and "\nMap\n" in text
        assert "Used by 1 map and 1 data collection" in text
        assert "1 data collection follows this map." in text
        assert "Maps (1)" in text and "Data collections (1)" in text
        assert "Shared with Your organization" in text
        assert 'href="https://p.example/items/m1">Open in portal' in text
        assert "Items you can't open are not listed here." in text

    def test_an_unused_layer_says_so_with_no_list(self, mod: ModuleType) -> None:
        mod.UsageDialog(None, "Parcels", "data_layer", Usage(), "https://p.example")
        text = "\n".join(_Label.shown)
        assert "Nothing uses this yet" in text and "Layer" in text
        assert "Open in portal" not in text and "follows" not in text

    def test_titles_are_shown_as_typed_never_as_markup(self, mod: ModuleType) -> None:
        nasty = "<b>Pumps</b><img src=x>"
        usage = Usage(dependents=[{"id": "m", "type": "map", "title": nasty, "access": "org"}])
        mod.UsageDialog(None, nasty, "map", usage, "https://p.example")
        assert _Label.formats[nasty] == 2
        link = next(t for t in _Label.formats if "Open in portal" in t)
        assert _Label.formats[link] == 1
        assert _Label.formats["Shared with Your organization"] == 2
