# SPDX-License-Identifier: AGPL-3.0-or-later
"""Created-feature id capture in the push-edits flow.

The defect: pushed creates used to drop the portal-assigned id, so
pushing again before a commit re-created every one of them
server-side. Pinned here: the create op returns the id from the
append response, the write-back stamps it into the clone flow's
portal-id column when present (and only logs when absent), and an
added feature that already carries a portal id re-pushes as an
update, not a second create.
"""
from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from gratisgis_client.endpoints.features import AppendResult
from gratisgis_qgis.offline.clone import PORTAL_ID_PROPERTY
from tests.plugin.conftest import install_qgis_stub

_WIDGET_NAMES = [
    "QComboBox",
    "QDialog",
    "QDialogButtonBox",
    "QFormLayout",
    "QLabel",
    "QListWidget",
    "QListWidgetItem",
    "QMessageBox",
    "QVBoxLayout",
    "QWidget",
]


@pytest.fixture
def dialog_mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    install_qgis_stub(
        monkeypatch,
        {
            "qgis.core": {
                "QgsFeature": type("QgsFeature", (), {}),
                "QgsProject": type("QgsProject", (), {}),
                "QgsVectorLayer": type("QgsVectorLayer", (), {}),
            },
            "qgis.PyQt.QtCore": {
                "Qt": type("Qt", (), {}),
                "QSettings": type("QSettings", (), {}),
            },
            "qgis.PyQt.QtWidgets": {
                name: type(name, (), {}) for name in _WIDGET_NAMES
            },
        },
    )
    import gratisgis_qgis.ui.push_edits_dialog as mod

    return mod


class TestApplyOpReturnsCreatedId:
    def _client(self, result: AppendResult) -> SimpleNamespace:
        calls: list[dict[str, Any]] = []

        def append(**kwargs: Any) -> AppendResult:
            calls.append(kwargs)
            return result

        return SimpleNamespace(
            features=SimpleNamespace(append=append), _calls=calls
        )

    def test_create_returns_first_global_id(self, dialog_mod: ModuleType) -> None:
        from gratisgis_qgis.edit.sync import SyncOp

        client = self._client(AppendResult(inserted=1, global_ids=["gid-1"]))
        op = SyncOp(kind="create", qgis_fid=-2, portal_id=None, properties={"k": 1})
        new_id = dialog_mod._apply_op(client, item_id="i", layer_id="l", op=op)
        assert new_id == "gid-1"

    def test_create_without_ids_returns_none(self, dialog_mod: ModuleType) -> None:
        from gratisgis_qgis.edit.sync import SyncOp

        client = self._client(AppendResult(inserted=1))
        op = SyncOp(kind="create", qgis_fid=-2, portal_id=None, properties={"k": 1})
        assert dialog_mod._apply_op(client, item_id="i", layer_id="l", op=op) is None


class TestBaseHeads:
    def _client(self) -> SimpleNamespace:
        calls: list[tuple[str, dict[str, Any]]] = []

        def update(**kwargs: Any) -> None:
            calls.append(("update", kwargs))

        def delete(**kwargs: Any) -> None:
            calls.append(("delete", kwargs))

        return SimpleNamespace(
            features=SimpleNamespace(update=update, delete=delete), _calls=calls
        )

    def test_update_and_delete_carry_the_head(self, dialog_mod: ModuleType) -> None:
        from gratisgis_qgis.edit.sync import SyncOp

        client = self._client()
        heads = {"a": "obs-a", "b": "obs-b"}
        up = SyncOp(kind="update", qgis_fid=1, portal_id="a", properties={"k": 1})
        de = SyncOp(kind="delete", qgis_fid=2, portal_id="b")
        dialog_mod._apply_op(client, item_id="i", layer_id="l", op=up, base_heads=heads)
        dialog_mod._apply_op(client, item_id="i", layer_id="l", op=de, base_heads=heads)
        assert client._calls[0][1]["base_observation_id"] == "obs-a"
        assert client._calls[1][1]["base_observation_id"] == "obs-b"

    def test_unknown_row_sends_no_base(self, dialog_mod: ModuleType) -> None:
        from gratisgis_qgis.edit.sync import SyncOp

        client = self._client()
        up = SyncOp(kind="update", qgis_fid=1, portal_id="zz", properties={"k": 1})
        dialog_mod._apply_op(client, item_id="i", layer_id="l", op=up, base_heads={})
        assert client._calls[0][1]["base_observation_id"] is None


def test_portal_observation_ids() -> None:
    from gratisgis_qgis.offline.reader import portal_observation_ids

    body = {
        "features": [
            {"id": "a", "properties": {"_observation_id": "o1"}},
            {"properties": {"_global_id": "b", "_observation_id": "o2"}},
            {"id": "c", "properties": {}},
        ]
    }
    assert portal_observation_ids(body) == {"a": "o1", "b": "o2"}
    assert portal_observation_ids(None) == {}


class _FakeField:
    def __init__(self, name: str) -> None:
        self._name = name

    def name(self) -> str:  # QGIS API name
        return self._name


class _FakeFields:
    def __init__(self, names: list[str]) -> None:
        self._fields = [_FakeField(n) for n in names]

    def indexOf(self, name: str) -> int:  # QGIS API name
        for i, f in enumerate(self._fields):
            if f.name() == name:
                return i
        return -1

    def count(self) -> int:  # QGIS API name
        return len(self._fields)

    def __iter__(self) -> Any:
        return iter(self._fields)

    def __getitem__(self, i: int) -> _FakeField:
        return self._fields[i]


class _FakeLayer:
    def __init__(self, field_names: list[str]) -> None:
        self._fields = _FakeFields(field_names)
        self.changed: list[tuple[int, int, str]] = []

    def fields(self) -> _FakeFields:  # QGIS API name
        return self._fields

    def changeAttributeValue(self, fid: int, idx: int, value: str) -> bool:  # QGIS API name
        self.changed.append((fid, idx, value))
        return True


class TestWriteBackCreatedIds:
    def test_writes_into_portal_id_column(self, dialog_mod: ModuleType) -> None:
        layer = _FakeLayer(["name", PORTAL_ID_PROPERTY])
        dialog_mod._write_back_created_ids(layer, [(-2, "gid-1"), (-3, "gid-2")])
        assert layer.changed == [(-2, 1, "gid-1"), (-3, 1, "gid-2")]

    def test_absent_column_logs_and_skips(self, dialog_mod: ModuleType) -> None:
        # The common live-OAPIF case: the layer's schema is the
        # portal layer's own fields, no local bookkeeping column.
        # Best-effort means no writes, no exception.
        layer = _FakeLayer(["name"])
        dialog_mod._write_back_created_ids(layer, [(-2, "gid-1")])
        assert layer.changed == []

    def test_no_created_ids_is_a_noop(self, dialog_mod: ModuleType) -> None:
        layer = _FakeLayer([PORTAL_ID_PROPERTY])
        dialog_mod._write_back_created_ids(layer, [])
        assert layer.changed == []

    def test_missing_layer_is_a_noop(self, dialog_mod: ModuleType) -> None:
        dialog_mod._write_back_created_ids(None, [(-2, "gid-1")])


class _FakeFeat:
    """Duck-typed QgsFeature: mapping access + fields/attributes."""

    def __init__(self, values: dict[str, Any]) -> None:
        self._values = values
        self._names = list(values.keys())

    def __getitem__(self, key: str) -> Any:
        if key not in self._values:
            raise KeyError(key)
        return self._values[key]

    def hasGeometry(self) -> bool:  # QGIS API name
        return False

    def fields(self) -> _FakeFields:  # QGIS API name
        return _FakeFields(self._names)

    def attribute(self, i: int) -> Any:  # QGIS API name
        return self._values[self._names[i]]


class _FakeBuffer:
    def __init__(self, added: dict[int, _FakeFeat]) -> None:
        self._added = added

    def addedFeatures(self) -> dict[int, _FakeFeat]:  # QGIS API name
        return self._added

    def changedGeometries(self) -> dict[int, Any]:  # QGIS API name
        return {}

    def changedAttributeValues(self) -> dict[int, Any]:  # QGIS API name
        return {}

    def deletedFeatureIds(self) -> list[int]:  # QGIS API name
        return []


class _FakeEditLayer:
    def __init__(self, added: dict[int, _FakeFeat]) -> None:
        self._buffer = _FakeBuffer(added)

    def editBuffer(self) -> _FakeBuffer:  # QGIS API name
        return self._buffer

    def fields(self) -> _FakeFields:  # QGIS API name
        return _FakeFields([])


class TestCollectEditsRePush:
    def test_added_feature_with_written_back_id_becomes_update(
        self, dialog_mod: ModuleType
    ) -> None:
        # After a successful push + write-back the feature still sits
        # in the edit buffer as an add; the second push must send an
        # update addressed at the portal id, not a duplicate create.
        feat = _FakeFeat({PORTAL_ID_PROPERTY: "gid-1", "name": "x"})
        layer = _FakeEditLayer({-2: feat})
        [edit] = dialog_mod._collect_edits(layer)
        assert edit.kind == "update"
        assert edit.portal_id == "gid-1"
        # The bookkeeping column itself must not be pushed as data.
        assert edit.properties == {"name": "x"}

    def test_added_feature_without_id_stays_a_create(
        self, dialog_mod: ModuleType
    ) -> None:
        feat = _FakeFeat({"name": "x"})
        layer = _FakeEditLayer({-2: feat})
        [edit] = dialog_mod._collect_edits(layer)
        assert edit.kind == "create"
        assert edit.portal_id is None
        assert edit.properties == {"name": "x"}


class TestViewOnlyUser:
    """A user who cannot edit gets one message before anything runs."""

    def test_sync_stops_with_one_message_before_stamping_or_sending(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown: list[str] = []
        monkeypatch.setattr(
            dialog_mod.QMessageBox,
            "warning",
            staticmethod(lambda _p, title, _t: shown.append(title)),
            raising=False,
        )
        monkeypatch.setattr(dialog_mod, "can_edit_item", lambda _p, _i: False)
        touched: list[str] = []
        def stamp(*_a: Any) -> bool:
            touched.append("stamp")
            return True

        monkeypatch.setattr(dialog_mod, "_stamp_minted_ids", stamp)
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        dlg._plan = SimpleNamespace(ops=[object()], is_empty=False)
        dlg._connection_combo = SimpleNamespace(currentData=lambda: "demo")
        dlg._target_item_id = "item"
        dlg._target_layer_id = "layer"
        dlg._store = SimpleNamespace(
            get=lambda _n: SimpleNamespace(is_discovered=True)
        )
        dlg._on_push()
        assert shown == ["You cannot edit this layer"]
        assert touched == []


class TestOverwriteKeepsTheVersion:
    """Choosing "Overwrite with mine" still guards against newer edits."""

    def _fake_box(self, choose: str) -> type:
        class _Box:
            Icon = SimpleNamespace(Warning=0)
            ButtonRole = SimpleNamespace(DestructiveRole=0, AcceptRole=1)
            StandardButton = SimpleNamespace(Cancel=2)

            def __init__(self, *_a: Any) -> None:
                self._buttons: dict[str, object] = {}
                self._n = 0

            def setIcon(self, *_a: Any) -> None: ...
            def setWindowTitle(self, *_a: Any) -> None: ...
            def setText(self, *_a: Any) -> None: ...
            def setInformativeText(self, *_a: Any) -> None: ...
            def exec(self) -> None: ...

            def addButton(self, label: Any, *_r: Any) -> object:
                btn = object()
                self._buttons[str(label)] = btn
                return btn

            def clickedButton(self) -> object:
                return self._buttons[choose]

        return _Box

    def test_overwrite_rows_keep_their_base(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gratisgis_qgis.edit.sync import SyncOp
        from gratisgis_qgis.offline.sync_state import Conflict

        monkeypatch.setattr(
            dialog_mod, "QMessageBox", self._fake_box("Overwrite with mine")
        )
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        dlg._base_heads = {"a": "obs-a", "b": "obs-b"}
        ops = [SyncOp(kind="update", qgis_fid=1, portal_id="a", properties={"k": 1})]
        conflicts = [Conflict("a", 1, "update", "changed")]
        assert dlg._resolve_conflicts(ops, conflicts) == ops
        assert dlg._base_heads == {"a": "obs-a", "b": "obs-b"}


class TestWipeGuards:
    """Nothing that reads as "delete the whole layer" is sent unseen."""

    def _ops(self, deletes: int, updates: int = 0) -> list[Any]:
        from gratisgis_qgis.edit.sync import SyncOp

        ops = [
            SyncOp(kind="delete", qgis_fid=None, portal_id=f"d{i}")
            for i in range(deletes)
        ]
        ops += [
            SyncOp(kind="update", qgis_fid=i, portal_id=f"u{i}", properties={"k": 1})
            for i in range(updates)
        ]
        return ops

    @pytest.mark.parametrize(
        ("deletes", "size", "warns"),
        [
            (43, 43, True),  # Shae's case: every feature
            (30, 43, True),  # most of them
            (3, 6, True),  # exactly half
            (2, 2, False),  # too few to be a wipe
            (3, 100, False),  # a normal clean-up
            (5, 0, False),  # no baseline to compare with
            (25, 1000, True),  # a big layer still asks for a big delete
            (24, 1000, False),
        ],
    )
    def test_mass_delete_warning(
        self, dialog_mod: ModuleType, deletes: int, size: int, warns: bool
    ) -> None:
        text = dialog_mod.mass_delete_warning(self._ops(deletes), size)
        assert (text is not None) is warns
        if text:
            assert str(deletes) in text

    def _dialog(
        self,
        dialog_mod: ModuleType,
        monkeypatch: pytest.MonkeyPatch,
        *,
        source: str,
        subset: str = "",
        has_id: bool = True,
        ops: list[Any] | None = None,
        baseline: int = 43,
    ) -> Any:
        monkeypatch.setattr(
            dialog_mod, "read_clone_source", lambda _p: SimpleNamespace()
        )
        monkeypatch.setattr(
            dialog_mod, "read_baseline", lambda _p: {str(i): 1 for i in range(baseline)}
        )
        layer = SimpleNamespace(
            source=lambda: source,
            subsetString=lambda: subset,
            fields=lambda: SimpleNamespace(indexOf=lambda _n: 0 if has_id else -1),
        )
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        dlg._plan = SimpleNamespace(ops=ops or [])
        return dlg, layer

    def _record(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch, answer: Any = None
    ) -> list[str]:
        shown: list[str] = []

        def note(_p: Any, title: str, *_a: Any) -> Any:
            shown.append(title)
            return answer

        for name in ("critical", "warning", "question"):
            monkeypatch.setattr(
                dialog_mod.QMessageBox, name, staticmethod(note), raising=False
            )
        return shown

    @pytest.mark.parametrize("table", ["gratisgis_baseline", "gratisgis_source"])
    def test_internal_tables_are_refused_at_the_send(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch, table: str
    ) -> None:
        shown = self._record(dialog_mod, monkeypatch)
        dlg, layer = self._dialog(
            dialog_mod,
            monkeypatch,
            source=f"/tmp/t.gpkg|layername={table}",
            ops=self._ops(43),
        )
        assert dlg._safe_to_send(layer) is False
        assert shown == ["This is not the layer's data"]

    def test_table_without_portal_ids_is_refused(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown = self._record(dialog_mod, monkeypatch)
        dlg, layer = self._dialog(
            dialog_mod,
            monkeypatch,
            source="/tmp/t.gpkg|layername=renamed",
            has_id=False,
            ops=self._ops(43),
        )
        assert dlg._safe_to_send(layer) is False
        assert shown == ["This is not the layer's data"]

    def test_filtered_layer_is_refused(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown = self._record(dialog_mod, monkeypatch)
        dlg, layer = self._dialog(
            dialog_mod,
            monkeypatch,
            source="/tmp/t.gpkg|layername=trails",
            subset='"name" = \'x\'',
            ops=self._ops(30),
        )
        assert dlg._safe_to_send(layer) is False
        assert shown == ["The layer has a filter"]

    def test_mass_delete_needs_a_yes_and_defaults_to_no(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sb = dialog_mod.QMessageBox
        sb.StandardButton = SimpleNamespace(Yes=1, No=2)
        shown = self._record(dialog_mod, monkeypatch, answer=sb.StandardButton.No)
        dlg, layer = self._dialog(
            dialog_mod,
            monkeypatch,
            source="/tmp/t.gpkg|layername=trails",
            ops=self._ops(43),
        )
        assert dlg._safe_to_send(layer) is False
        assert shown == ["Delete most of the layer?"]
        self._record(dialog_mod, monkeypatch, answer=sb.StandardButton.Yes)
        assert dlg._safe_to_send(layer) is True

    def test_a_normal_plan_goes_through_silently(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown = self._record(dialog_mod, monkeypatch)
        dlg, layer = self._dialog(
            dialog_mod,
            monkeypatch,
            source="/tmp/t.gpkg|layername=trails",
            ops=self._ops(1, 5),
        )
        assert dlg._safe_to_send(layer) is True
        assert shown == []
