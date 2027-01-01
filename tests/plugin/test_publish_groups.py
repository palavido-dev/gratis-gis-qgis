# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sharing with groups at publish time.

The portal decides who may share with which group, so a refused share
must come back as a note, never undo a publish that worked.
"""
from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from gratisgis_qgis.publish.group_share import (
    cannot_open_text,
    layers_groups_cannot_open,
    share_failure_text,
    share_item_with_groups,
)
from gratisgis_qgis.tasks import InlineTaskHandle
from tests.plugin.conftest import install_qgis_stub


class _Items:
    def __init__(self, refuse: set[str] | None = None) -> None:
        self.shared: list[tuple[str, str]] = []
        self._refuse = refuse or set()

    def share_with_group(self, item_id: str, group_id: str) -> None:
        if group_id in self._refuse:
            raise RuntimeError("403")
        self.shared.append((item_id, group_id))


class TestShareItemWithGroups:
    def test_shares_with_each_group_once(self) -> None:
        items = _Items()
        failed = share_item_with_groups(
            SimpleNamespace(items=items), "i1", ["g1", "g2", "g1"]
        )
        assert failed == []
        assert items.shared == [("i1", "g1"), ("i1", "g2")]

    def test_refusal_is_returned_and_the_rest_still_go(self) -> None:
        items = _Items(refuse={"g1"})
        failed = share_item_with_groups(
            SimpleNamespace(items=items), "i1", ["g1", "g2"]
        )
        assert failed == ["g1"]
        assert items.shared == [("i1", "g2")]

    def test_no_groups_is_a_no_op(self) -> None:
        items = _Items()
        assert share_item_with_groups(SimpleNamespace(items=items), "i1", None) == []
        assert items.shared == []


class TestShareFailureText:
    def test_empty_when_nothing_failed(self) -> None:
        assert share_failure_text([], {}) == ""

    def test_names_the_groups_and_points_to_sharing(self) -> None:
        text = share_failure_text(["g1", "g9"], {"g1": "Roads crew"})
        assert "Roads crew" in text and "g9" in text
        assert "Sharing..." in text


class _Box:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.checked = False

    def isChecked(self) -> bool:
        return self.checked

    def deleteLater(self) -> None:
        pass


class _Layout:
    def __init__(self) -> None:
        self.widgets: list[Any] = []

    def setContentsMargins(self, *_a: int) -> None:
        pass

    def addWidget(self, w: Any) -> None:
        self.widgets.append(w)

    def removeWidget(self, w: Any) -> None:
        self.widgets.remove(w)

    def count(self) -> int:
        return len(self.widgets)

    def takeAt(self, _i: int) -> Any:
        w = self.widgets.pop(0)
        return SimpleNamespace(widget=lambda: w)


class _Container:
    def __init__(self) -> None:
        self.visible = False

    def setVisible(self, v: bool) -> None:
        self.visible = v


@pytest.fixture
def picker(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    install_qgis_stub(
        monkeypatch,
        {
            "qgis.PyQt.QtWidgets": {
                n: type(n, (), {})
                for n in ("QCheckBox", "QLabel", "QVBoxLayout", "QWidget")
            }
        },
    )
    import gratisgis_qgis.ui.group_picker as m

    # The module may already be imported with other stubs; pin ours.
    monkeypatch.setattr(m, "QCheckBox", _Box)
    monkeypatch.setattr(m, "QLabel", _Box)
    monkeypatch.setattr(m, "QVBoxLayout", lambda _w: _Layout())
    monkeypatch.setattr(m, "QWidget", lambda _p=None: _Container())
    return m


class TestGroupPicker:
    def test_fill_shows_a_box_per_group_and_reads_ticks(self, picker: ModuleType) -> None:
        box, layout = _Container(), _Layout()
        boxes: list[tuple[str, Any]] = []
        picker.fill_group_box(box, layout, [("g1", "A"), ("g2", "B")], boxes)
        assert box.visible and [b.text for _g, b in boxes] == ["A", "B"]
        boxes[1][1].checked = True
        assert picker.chosen_group_ids(boxes) == ["g2"]

    def test_refill_replaces_and_empty_hides(self, picker: ModuleType) -> None:
        box, layout = _Container(), _Layout()
        boxes: list[tuple[str, Any]] = []
        picker.fill_group_box(box, layout, [("g1", "A")], boxes)
        picker.fill_group_box(box, layout, [("g3", "C")], boxes)
        assert [g for g, _b in boxes] == ["g3"]
        picker.fill_group_box(box, layout, [], boxes)
        assert boxes == [] and not box.visible

    def test_make_group_box_starts_hidden(self, picker: ModuleType) -> None:
        box, _layout = picker.make_group_box(None)
        assert not box.visible

    def test_load_groups_sorts_by_name(
        self, picker: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        groups = [
            SimpleNamespace(id="2", name="b"),
            SimpleNamespace(id="1", name="A"),
            SimpleNamespace(id="9", name="not mine"),
        ]
        client = SimpleNamespace(
            groups=SimpleNamespace(list=lambda: groups, my_group_ids=lambda _u: {"1", "2"})
        )
        monkeypatch.setattr(picker, "get_client", lambda _p: client)
        captured: dict[str, Any] = {}

        def fake_run(_d: str, fn: Any, ok: Any, _err: Any, **_kw: Any) -> None:
            ok(fn(InlineTaskHandle()))

        monkeypatch.setattr(picker, "run_in_task", fake_run)
        picker.load_groups(SimpleNamespace(user_id="u1"), lambda g: captured.setdefault("g", g))
        assert captured["g"] == [("1", "A"), ("2", "b")]

    def test_no_user_id_offers_no_groups(
        self, picker: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Any] = []

        def fake_run(_d: str, fn: Any, ok: Any, _err: Any, **_kw: Any) -> None:
            ok(fn(InlineTaskHandle()))

        monkeypatch.setattr(picker, "run_in_task", fake_run)
        picker.load_groups(SimpleNamespace(user_id=""), seen.append)
        assert seen == [[]]

    def test_load_groups_failure_gives_no_groups(
        self, picker: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Any] = []

        def fake_run(_d: str, _fn: Any, _ok: Any, err: Any, **_kw: Any) -> None:
            err(RuntimeError("down"))

        monkeypatch.setattr(picker, "run_in_task", fake_run)
        picker.load_groups(object(), seen.append)
        assert seen == [[]]


class TestRasterPipelineSharesWithGroups:
    def _run(self, monkeypatch: pytest.MonkeyPatch, refuse: set[str]) -> tuple[Any, _Items]:
        install_qgis_stub(
            monkeypatch,
            {
                "qgis.PyQt.QtCore": {
                    "Qt": type("Qt", (), {}),
                    "QTimer": type("QTimer", (), {}),
                    "QSettings": type("QSettings", (), {}),
                },
                "qgis.PyQt.QtWidgets": {
                    n: type(n, (), {})
                    for n in ("QApplication", "QCheckBox", "QComboBox", "QDialog",
                              "QDialogButtonBox", "QFileDialog", "QFormLayout",
                              "QHBoxLayout", "QLabel", "QLineEdit", "QListWidget",
                              "QListWidgetItem", "QMessageBox", "QPlainTextEdit",
                              "QProgressBar", "QPushButton", "QTextEdit",
                              "QVBoxLayout", "QWidget")
                },
            },
        )
        import gratisgis_qgis.ui.publish_raster_dialog as mod

        items = _Items(refuse)
        items.create = lambda **kw: SimpleNamespace(id="t1")  # type: ignore[attr-defined]
        items.delete = lambda _i: None  # type: ignore[attr-defined]
        client = SimpleNamespace(items=items, storage=SimpleNamespace(
            check_tile_layer_space=lambda **kw: SimpleNamespace(ok=True, reason=None),
            presign_upload=lambda **kw: (_ for _ in ()).throw(RuntimeError("stop")),
        ))
        monkeypatch.setattr(mod, "get_client", lambda _p: client)
        return mod, items

    def test_group_ids_are_accepted_by_the_pipeline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        mod, items = self._run(monkeypatch, set())
        with pytest.raises(RuntimeError):
            mod.run_raster_pipeline(
                InlineTaskHandle(), profile=None, file_path="x", file_name="x",
                size=1, title="t", description=None, access="private",
                needs_server_conversion=False, cleanup_notes=[], group_ids=["g1"],
            )
        # The failed upload never reaches the share step.
        assert items.shared == []


class _Client:
    def __init__(self, deps: Any, shares: dict[str, list[str]]) -> None:
        def dependencies(_i: str) -> Any:
            if isinstance(deps, Exception):
                raise deps
            return deps

        def list_group_shares(i: str) -> list[str]:
            if i not in shares:
                raise RuntimeError("403")
            return shares[i]

        self.items = SimpleNamespace(
            dependencies=dependencies, list_group_shares=list_group_shares
        )


class TestLayersGroupsCannotOpen:
    def test_a_private_layer_not_shared_with_the_group_is_named(self) -> None:
        c = _Client(
            [
                {"id": "a", "title": "Parcels", "access": "private"},
                {"id": "b", "title": "Roads", "access": "private"},
                {"id": "c", "title": "Open", "access": "org"},
            ],
            {"a": ["g1"], "b": []},
        )
        assert layers_groups_cannot_open(c, "m", ["g1"]) == [("Roads", ["g1"])]

    def test_lookup_failures_block_nothing(self) -> None:
        assert layers_groups_cannot_open(_Client(RuntimeError("x"), {}), "m", ["g1"]) == []
        c = _Client([{"id": "a", "title": "P", "access": "private"}], {})
        assert layers_groups_cannot_open(c, "m", ["g1"]) == []

    def test_no_groups_asks_nothing(self) -> None:
        assert layers_groups_cannot_open(_Client([], {}), "m", []) == []

    def test_text_names_layer_and_group(self) -> None:
        text = cannot_open_text([("Roads", ["g1"])], {"g1": "Crew"})
        assert '"Roads": Crew' in text and "Share the layers" in text
        assert cannot_open_text([], {}) == ""
