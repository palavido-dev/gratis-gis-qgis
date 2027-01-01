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
    install_qgis_stub(monkeypatch, {"qgis.PyQt.QtWidgets": widgets})
    import gratisgis_qgis.ui.update_map_dialog as m

    monkeypatch.setattr(m, "QMessageBox", _Box)
    monkeypatch.setattr(m, "QDialogButtonBox", SimpleNamespace(StandardButton=_Box.StandardButton))
    _Box.asked = []
    _Box.answer = 2
    return m


def _dialog(mod: ModuleType, monkeypatch: pytest.MonkeyPatch, wrote: list[Any]) -> Any:
    dlg = mod.UpdateMapDialog.__new__(mod.UpdateMapDialog)
    dlg._closed = False
    dlg._profile = object()
    dlg._project_data = {"layers": []}
    dlg._take_out = SimpleNamespace(isChecked=lambda: False)
    dlg._status = SimpleNamespace(setText=lambda _t: None)
    dlg._buttons = SimpleNamespace(button=lambda _b: SimpleNamespace(setEnabled=lambda _v: None))
    dlg._combo = SimpleNamespace(setEnabled=lambda _v: None)
    monkeypatch.setattr(mod, "get_client", lambda _p: object())
    def run(_d: str, fn: Any, ok: Any, _e: Any, **_k: Any) -> None:
        wrote.append("task")
        ok(fn(None))

    monkeypatch.setattr(mod, "run_in_task", run)
    monkeypatch.setattr(mod, "write_update", lambda *a: wrote.append("write"))
    dlg.accept = lambda: None
    return dlg


def _reading(count: int) -> Any:
    from gratisgis_qgis.publish.map_update import UpdateReading  # noqa: F401

    return SimpleNamespace(
        title="Crew map",
        data={"layers": [{"id": "s", "title": "A", "source": {"itemId": "a"}}]},
        updated_at="T",
        collection_count=count,
        collection_titles=["Pumps"] if count else [],
    )


def test_no_selection_asks_to_pick_a_map(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    wrote: list[Any] = []
    dlg = _dialog(mod, monkeypatch, wrote)
    dlg._combo = SimpleNamespace(currentData=lambda: None)
    dlg._on_update()
    assert wrote == [] and "Pick the map" in _Box.asked[0]


def test_saying_no_to_the_collections_question_writes_nothing(
    mod: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrote: list[Any] = []
    dlg = _dialog(mod, monkeypatch, wrote)
    dlg._confirm("m", _reading(1))
    assert "1 data collection follows this map: Pumps." in _Box.asked[0]
    assert "write" not in wrote


def test_yes_writes_and_reports(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    wrote: list[Any] = []
    dlg = _dialog(mod, monkeypatch, wrote)
    _Box.answer = 1
    dlg._confirm("m", _reading(1))
    assert "write" in wrote
    assert any(t.startswith("INFO Updated 'Crew map'") for t in _Box.asked)


def test_no_collections_means_no_question(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    wrote: list[Any] = []
    dlg = _dialog(mod, monkeypatch, wrote)
    dlg._confirm("m", _reading(0))
    assert "write" in wrote and not any("follow" in t for t in _Box.asked)
