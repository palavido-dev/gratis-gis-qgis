# SPDX-License-Identifier: AGPL-3.0-or-later
"""The update-map dialog's decisions, on a dialog built without Qt.

What matters here is what is asked before a write and that a "No"
writes nothing; the layer rules are in test_map_update.py.
"""
from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any, ClassVar

import pytest

from tests.plugin.conftest import install_qgis_stub

_WIDGETS = [
    "QCheckBox", "QComboBox", "QDialog", "QDialogButtonBox", "QLabel",
    "QMessageBox", "QVBoxLayout", "QWidget",
]


class _Box:
    asked: ClassVar[list[str]] = []
    answer: ClassVar[int] = 2

    class StandardButton:
        Yes = 1
        No = 2
        Ok = 4
        Cancel = 8

    @staticmethod
    def question(_p: Any, title: str, text: str, *_a: Any) -> int:
        _Box.asked.append(text)
        return _Box.answer

    @staticmethod
    def warning(_p: Any, title: str, text: str) -> None:
        _Box.asked.append("WARN " + text)

    @staticmethod
    def information(_p: Any, title: str, text: str) -> None:
        _Box.asked.append("INFO " + text)


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    widgets: dict[str, Any] = {n: type(n, (), {}) for n in _WIDGETS}
    widgets["QMessageBox"] = _Box
    widgets["QDialogButtonBox"] = SimpleNamespace(StandardButton=_Box.StandardButton)
    install_qgis_stub(
        monkeypatch,
        {
            "qgis.PyQt.QtWidgets": widgets,
            "qgis.PyQt.QtCore": {"Qt": SimpleNamespace(TextFormat=SimpleNamespace(PlainText=2))},
        },
    )
    import gratisgis_qgis.ui.update_map_dialog as m

    monkeypatch.setattr(m, "QMessageBox", _Box)
    monkeypatch.setattr(m, "QDialogButtonBox", SimpleNamespace(StandardButton=_Box.StandardButton))
    _Box.asked = []
    _Box.answer = 2
    return m


class _Text:
    def __init__(self) -> None:
        self.text = ""
        self.visible = True

    def setText(self, t: str) -> None:  # Qt API name
        self.text = t

    def setVisible(self, v: bool) -> None:  # Qt API name
        self.visible = v


class _Btn:
    enabled = False

    def setEnabled(self, v: bool) -> None:  # Qt API name
        self.enabled = v


def _dialog(mod: ModuleType, monkeypatch: pytest.MonkeyPatch, wrote: list[Any], reading: Any = None) -> Any:
    dlg = mod.UpdateMapDialog.__new__(mod.UpdateMapDialog)
    dlg._closed = False
    dlg._look = 0
    dlg._profile = object()
    dlg._project_data = {
        "layers": [
            {"id": "n1", "title": "Hydrants", "source": {"itemId": "hyd"}},
            {"id": "s", "title": "A", "source": {"itemId": "a"}},
        ]
    }
    dlg._reading = reading
    dlg._merge = None
    dlg._take_out = SimpleNamespace(
        isChecked=lambda: False, setVisible=lambda v: setattr(dlg, "_take_out_shown", v),
        setEnabled=lambda _v: None,
    )
    dlg._heading, dlg._lines, dlg._warning, dlg._status = _Text(), _Text(), _Text(), _Text()
    ok = _Btn()
    dlg._ok = ok
    dlg._buttons = SimpleNamespace(button=lambda _b: ok)
    dlg._combo = SimpleNamespace(setEnabled=lambda _v: None, currentData=lambda: "m")
    monkeypatch.setattr(mod, "get_client", lambda _p: object())

    def run(_d: str, fn: Any, ok_cb: Any, _e: Any, **_k: Any) -> None:
        wrote.append("task")
        ok_cb(fn(None))

    monkeypatch.setattr(mod, "run_in_task", run)
    monkeypatch.setattr(mod, "write_update", lambda *a: wrote.append("write"))
    monkeypatch.setattr(mod, "_tell_updated", lambda _p, title: wrote.append(f"told {title}"))
    dlg.accept = lambda: None
    return dlg


def _reading(count: int, with_hydrants: bool = False) -> Any:
    layers = [{"id": "s", "title": "A", "source": {"itemId": "a"}}]
    if with_hydrants:
        layers.append({"id": "h", "title": "Hydrants", "source": {"itemId": "hyd"}})
    return SimpleNamespace(
        title="Crew map",
        data={"layers": layers},
        updated_at="T",
        collection_count=count,
        collection_titles=["Pumps"] if count else [],
    )


def test_the_window_says_what_the_update_would_do(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    dlg = _dialog(mod, monkeypatch, [], _reading(2))
    dlg._show_merge()
    assert dlg._heading.text == "Crew map"
    assert dlg._lines.text.splitlines() == [
        "Adds 1 layer: Hydrants",
        "1 layer stays as it is",
        "Styling on the portal won't change.",
    ]
    assert dlg._ok.enabled
    assert dlg._warning.visible and dlg._warning.text.startswith("2 data collections follow this map.")


def test_nothing_new_switches_the_button_off(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    dlg = _dialog(mod, monkeypatch, [], _reading(2, with_hydrants=True))
    dlg._show_merge()
    assert dlg._lines.text.startswith("Nothing new to add")
    assert not dlg._ok.enabled and not dlg._warning.visible


def test_no_collections_means_no_highlighted_line(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    dlg = _dialog(mod, monkeypatch, [], _reading(0))
    dlg._show_merge()
    assert not dlg._warning.visible


def test_update_writes_and_tells_without_a_question(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    wrote: list[Any] = []
    dlg = _dialog(mod, monkeypatch, wrote, _reading(1))
    dlg._show_merge()
    dlg._on_update()
    assert "write" in wrote and "told Crew map" in wrote
    assert _Box.asked == []


def test_nothing_is_written_before_a_preview(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    wrote: list[Any] = []
    dlg = _dialog(mod, monkeypatch, wrote, None)
    dlg._on_update()
    assert wrote == []


def test_taking_out_a_field_marked_layer_asks_and_no_writes_nothing(
    mod: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrote: list[Any] = []
    reading = _reading(0)
    reading.data["layers"].append(
        {"id": "x", "title": "Old", "source": {"itemId": "old"}, "interactions": {"editingEnabled": True}}
    )
    dlg = _dialog(mod, monkeypatch, wrote, reading)
    dlg._take_out.isChecked = lambda: True
    dlg._show_merge()
    dlg._on_update()
    assert "Old" in _Box.asked[0] and "write" not in wrote
