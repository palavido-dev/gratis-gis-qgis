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
            def setDefaultButton(self, *_a: Any) -> None: ...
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

    def test_use_theirs_adopts_then_drops_those_ops(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gratisgis_qgis.edit.sync import SyncOp
        from gratisgis_qgis.offline.sync_state import Conflict

        monkeypatch.setattr(
            dialog_mod, "QMessageBox", self._fake_box("Use theirs (discard my change)")
        )
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        taken: list[Any] = []
        def _take(conflicts: Any) -> bool:
            taken.append(conflicts)
            return True

        dlg._adopt_theirs = _take
        ops = [SyncOp(kind="update", qgis_fid=1, portal_id="a", properties={"k": 1})]
        conflicts = [Conflict("a", 1, "update", "changed")]
        assert dlg._resolve_conflicts(ops, conflicts) == []
        assert taken == [conflicts]

    def test_use_theirs_that_fails_abandons_the_sync(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gratisgis_qgis.edit.sync import SyncOp
        from gratisgis_qgis.offline.sync_state import Conflict

        monkeypatch.setattr(
            dialog_mod, "QMessageBox", self._fake_box("Use theirs (discard my change)")
        )
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        dlg._adopt_theirs = lambda _c: False
        ops = [SyncOp(kind="update", qgis_fid=1, portal_id="a", properties={})]
        assert dlg._resolve_conflicts(ops, [Conflict("a", 1, "update", "x")]) is None

    def test_skip_writes_nothing_and_keeps_the_rest(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gratisgis_qgis.edit.sync import SyncOp
        from gratisgis_qgis.offline.sync_state import Conflict

        monkeypatch.setattr(
            dialog_mod, "QMessageBox", self._fake_box("Skip for now, send the rest")
        )
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)

        def _boom(_c: Any) -> bool:
            raise AssertionError("skip must not write anything")

        dlg._adopt_theirs = _boom
        keep = SyncOp(kind="update", qgis_fid=2, portal_id="b", properties={})
        clash = SyncOp(kind="update", qgis_fid=1, portal_id="a", properties={})
        assert dlg._resolve_conflicts([clash, keep], [Conflict("a", 1, "update", "x")]) == [keep]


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
            (3, 6, True),  # half of a tiny layer
            (2, 2, False),  # too few to be a wipe
            (3, 100, False),  # a normal clean-up
            (10, 100, True),  # a tenth of the layer
            (9, 100, False),
            (5, 0, False),  # no baseline to compare with
            (25, 100000, True),  # a big layer still asks for a big delete
            (24, 100000, False),
            (2000, 20000, True),  # 10 percent of a large layer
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
        is_data_table: bool = True,
    ) -> Any:
        monkeypatch.setattr(
            dialog_mod, "read_clone_source", lambda _p: SimpleNamespace()
        )
        monkeypatch.setattr(
            dialog_mod, "is_clone_data_table", lambda _p, _t: is_data_table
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


    def test_replacing_rows_asks_even_when_each_count_is_small(
        self, dialog_mod: ModuleType
    ) -> None:
        from gratisgis_qgis.edit.sync import SyncOp

        creates = [
            SyncOp(kind="create", qgis_fid=-i, portal_id=f"n{i}", properties={})
            for i in range(1, 5)
        ]
        text = dialog_mod.mass_delete_warning(self._ops(4) + creates, 10000)
        assert text is not None
        assert "replaces them" in text
        # Many creates and one delete is not a replace.
        assert dialog_mod.mass_delete_warning(self._ops(1) + creates, 10000) is None

    def test_a_subset_table_of_the_clone_is_refused(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown = self._record(dialog_mod, monkeypatch)
        dlg, layer = self._dialog(
            dialog_mod,
            monkeypatch,
            source="/tmp/t.gpkg|layername=trails_clip",
            ops=self._ops(30),
            is_data_table=False,
        )
        assert dlg._safe_to_send(layer) is False
        assert shown == ["This is not the layer's data"]


class TestReaderIdsAndFields:
    """The reader, not only the planner: what a real GeoPackage row gives."""

    def _feature(self, fields: dict[str, Any], origins: dict[str, str] | None = None) -> Any:
        names = list(fields)
        origin_of = origins or {}

        class _Fields:
            def names(self) -> list[str]:
                return names

            def fieldOrigin(self, i: int) -> str:  # QGIS API name
                return origin_of.get(names[i], "provider")

            def __iter__(self) -> Any:
                return iter(
                    SimpleNamespace(name=(lambda n=n: n)) for n in names
                )

        return SimpleNamespace(
            fields=lambda: _Fields(),
            attributes=lambda: list(fields.values()),
        )

    def test_row_number_is_never_a_portal_id(self) -> None:
        from gratisgis_qgis.offline.reader import _global_id_of

        props = {"fid": 44, "id": 7, "_global_id": "x", "_portal_id": None}
        assert _global_id_of(props, "_portal_id") is None

    @pytest.mark.parametrize("bad", ["44", "", "NULL", "not-a-uuid", "  "])
    def test_only_a_uuid_in_portal_id_counts(self, bad: str) -> None:
        from gratisgis_qgis.offline.reader import _global_id_of

        assert _global_id_of({"_portal_id": bad, "fid": 3}, "_portal_id") is None

    def test_a_uuid_in_portal_id_is_kept(self) -> None:
        from gratisgis_qgis.offline.reader import _global_id_of

        gid = "0190a5b0-0000-7000-8000-000000000001"
        assert _global_id_of({"_portal_id": f" {gid} "}, "_portal_id") == gid

    def test_new_row_with_a_row_number_becomes_a_create_with_a_uuid(self) -> None:
        from gratisgis_qgis.offline.reader import _global_id_of
        from gratisgis_qgis.offline.sync_state import LocalFeature, plan_local_changes

        gid = _global_id_of({"fid": 44, "_portal_id": None, "label": "D"}, "_portal_id")
        live = [
            LocalFeature(
                qgis_fid=44,
                global_id=gid,
                attr_hash="a",
                geom_hash="g",
                geometry=None,
                properties={"label": "D", "_observation_id": None},
            )
        ]
        [change] = plan_local_changes(live, {})
        assert change.kind == "create"
        import uuid

        assert str(uuid.UUID(change.portal_id)) == change.portal_id
        assert "_observation_id" not in (change.properties or {})

    def test_joined_and_virtual_fields_are_not_attributes(self) -> None:
        from gratisgis_qgis.offline import reader

        feature = self._feature(
            {"name": "a", "joined_x": 1, "virt": 2},
            {"joined_x": "join", "virt": "expression"},
        )
        import pytest as _pt

        mp = _pt.MonkeyPatch()
        try:
            mp.setattr(reader, "_provider_origin", lambda: "provider")
            assert reader._properties_of(feature) == {"name": "a"}
        finally:
            mp.undo()


class TestPartialBaseline:
    """After a sync where only some changes landed, only those move."""

    def test_only_what_succeeded_moves_the_baseline(
        self, dialog_mod: ModuleType
    ) -> None:
        from gratisgis_qgis.edit.sync import SyncOp
        from gratisgis_qgis.offline.sync_state import BaselineEntry, LocalFeature

        def entry(tag: str, stamp: str | None = "t0") -> BaselineEntry:
            return BaselineEntry(attr_hash=tag, geom_hash=tag, portal_edited_at=stamp)

        def local(gid: str, tag: str) -> LocalFeature:
            return LocalFeature(
                qgis_fid=1,
                global_id=gid,
                attr_hash=tag,
                geom_hash=tag,
                geometry=None,
                properties={},
            )

        baseline = {"a": entry("a0"), "b": entry("b0"), "c": entry("c0")}
        live = [local("a", "a1"), local("b", "b1"), local("d", "d1")]
        succeeded = [
            SyncOp(kind="update", qgis_fid=1, portal_id="a", properties={"k": 1}),
            SyncOp(kind="delete", qgis_fid=None, portal_id="c"),
            SyncOp(kind="create", qgis_fid=-1, portal_id="d", properties={}),
        ]
        # The portal's fresh stamps for what it now holds.
        stamps = {"a": "t1", "b": "t0", "d": "t2"}
        out = dialog_mod.merge_partial_baseline(baseline, live, stamps, succeeded)

        assert set(out) == {"a", "b", "d"}  # c deleted, d added
        assert out["a"].attr_hash == "a1" and out["a"].portal_edited_at == "t1"
        assert out["d"].attr_hash == "d1" and out["d"].portal_edited_at == "t2"
        # b's update failed: still the old entry, so it stays pending.
        assert out["b"] == baseline["b"]

    def test_nothing_succeeded_changes_nothing(self, dialog_mod: ModuleType) -> None:
        from gratisgis_qgis.offline.sync_state import BaselineEntry

        baseline = {"a": BaselineEntry("x", "y", "t")}
        assert dialog_mod.merge_partial_baseline(baseline, [], {}, []) == baseline


class TestDeleteOfAFeatureAlreadyGone:
    """A delete whose goal state is already reached is a success."""

    def _client(self, message: str | None, raises: bool = True) -> Any:
        from gratisgis_client.errors import NotFoundError

        def delete(**_k: Any) -> None:
            if raises:
                body = {"statusCode": 404, "message": message} if message else None
                raise NotFoundError(message or "Not found", status=404, body=body)

        return SimpleNamespace(features=SimpleNamespace(delete=delete))

    def _op(self) -> Any:
        from gratisgis_qgis.edit.sync import SyncOp

        return SyncOp(kind="delete", qgis_fid=None, portal_id="gone")

    def test_feature_not_found_counts_as_done(self, dialog_mod: ModuleType) -> None:
        client = self._client("Feature not found")
        assert (
            dialog_mod._apply_op(client, item_id="i", layer_id="l", op=self._op())
            is None
        )

    @pytest.mark.parametrize(
        "message", ["Layer not found", "Item not found", "Not Found", None]
    )
    def test_a_missing_layer_or_item_still_fails(
        self, dialog_mod: ModuleType, message: str | None
    ) -> None:
        from gratisgis_client.errors import NotFoundError

        client = self._client(message)
        with pytest.raises(NotFoundError):
            dialog_mod._apply_op(client, item_id="i", layer_id="l", op=self._op())

    def test_other_errors_still_fail(self, dialog_mod: ModuleType) -> None:
        from gratisgis_client.errors import PortalError

        def delete(**_k: Any) -> None:
            raise PortalError("boom", status=500, body=None)

        client = SimpleNamespace(features=SimpleNamespace(delete=delete))
        with pytest.raises(PortalError):
            dialog_mod._apply_op(client, item_id="i", layer_id="l", op=self._op())


class TestPartialSyncThenResync:
    """A sync where some changes land and some fail, then a second sync.

    Runs the real planner, the real op sender and the real baseline merge
    end to end with a stand-in portal client, because the QGIS dialog
    itself cannot be driven here. The second sync must send only what
    failed the first time.
    """

    def _sync(
        self,
        dialog_mod: ModuleType,
        live: list[Any],
        baseline: dict[str, Any],
        client: Any,
    ) -> tuple[list[Any], list[Any], dict[str, Any]]:
        """One sync through the shipped push loop and the shipped finish step.

        The loop is ``push_ops`` and the end of the sync is the dialog's
        own ``_finish_push``; only the QGIS and disk edges are stubbed, so
        a regression in either shows up here.
        """
        from gratisgis_qgis.edit.sync import build_sync_plan
        from gratisgis_qgis.offline.sync_state import plan_local_changes

        ops = build_sync_plan(plan_local_changes(live, baseline)).ops
        outcome = dialog_mod.push_ops(
            client,
            ops,
            item_id="i",
            layer_id="l",
            base_heads={},
            is_canceled=lambda: False,
            set_progress=lambda _pct: None,
        )
        store = {"baseline": baseline}
        stamps = {f.global_id: "t1" for f in live if f.global_id}

        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        dlg._push_task = object()
        dlg._plan = None
        dlg._layer_combo = SimpleNamespace(setEnabled=lambda _v: None)
        dlg._connection_combo = SimpleNamespace(setEnabled=lambda _v: None)
        dlg._summary_label = SimpleNamespace(setText=lambda _t: None)
        dlg.accept = lambda: None  # type: ignore[method-assign]

        def partial(
            _p: Any, _l: Any, _g: Any, _i: Any, _li: Any, succeeded: Any, **_k: Any
        ) -> None:
            store["baseline"] = dialog_mod.merge_partial_baseline(
                store["baseline"], live, stamps, succeeded
            )

        def full(*_a: Any, **_k: Any) -> None:
            store["baseline"] = dialog_mod.merge_partial_baseline(
                store["baseline"], live, stamps, outcome.succeeded
            )

        for name in ("warning", "information", "critical"):
            setattr(dialog_mod.QMessageBox, name, staticmethod(lambda *_a: None))
        dlg._refresh_baseline_partial = partial  # type: ignore[method-assign]
        dlg._refresh_baseline = full  # type: ignore[method-assign]
        dlg._finish_push(
            outcome,
            ops=ops,
            ok_button=SimpleNamespace(setEnabled=lambda _v: None),
            is_clone=True,
            gpkg_path="/tmp/clone.gpkg",
            profile=None,
            layer=None,
            item_id="i",
            layer_id="l",
        )
        return ops, [op for op, _msg in outcome.failures], store["baseline"]

    def test_second_sync_sends_only_what_failed(self, dialog_mod: ModuleType) -> None:
        from gratisgis_client.errors import NotFoundError, PortalError
        from gratisgis_qgis.offline.sync_state import BaselineEntry, LocalFeature

        A, B, C, D, N = (
            f"0190a5b0-0000-7000-8000-00000000000{i}" for i in (1, 2, 3, 4, 5)
        )

        def entry(tag: str) -> BaselineEntry:
            return BaselineEntry(attr_hash=tag, geom_hash=tag, portal_edited_at="t0")

        def feat(gid: str, tag: str) -> LocalFeature:
            return LocalFeature(
                qgis_fid=1,
                global_id=gid,
                attr_hash=tag,
                geom_hash=tag,
                geometry={"type": "Point", "coordinates": [0, 0]},
                properties={"k": tag},
            )

        # A and B were edited, C was deleted, D was deleted, N is new.
        baseline = {A: entry("a0"), B: entry("b0"), C: entry("c0"), D: entry("d0")}
        live = [feat(A, "a1"), feat(B, "b1"), feat(N, "n1")]
        broken = {"update": {B}, "create": {N}}
        gone = {D}
        sent: list[tuple[str, str]] = []

        def make_client(fail: bool) -> Any:
            def update(**k: Any) -> None:
                fid = k["feature_id"]
                if fail and fid in broken["update"]:
                    raise PortalError("boom", status=500, body=None)
                sent.append(("update", fid))

            def delete(**k: Any) -> None:
                fid = k["feature_id"]
                if fid in gone:
                    # Already deleted by someone else.
                    raise NotFoundError(
                        "Feature not found",
                        status=404,
                        body={"message": "Feature not found"},
                    )
                sent.append(("delete", fid))

            def append(**k: Any) -> Any:
                gid = k["features"][0].global_id
                if fail and gid in broken["create"]:
                    raise PortalError("boom", status=500, body=None)
                sent.append(("create", gid))
                return SimpleNamespace(global_ids=[gid])

            return SimpleNamespace(
                features=SimpleNamespace(update=update, delete=delete, append=append)
            )

        # First sync: B's update and N's create fail; the rest land. D is
        # already gone, which counts as done.
        ops1, failed1, baseline1 = self._sync(
            dialog_mod, live, baseline, make_client(fail=True)
        )
        assert {(o.kind, o.portal_id) for o in ops1} == {
            ("update", A), ("update", B), ("delete", C), ("delete", D), ("create", N),
        }
        assert {(o.kind, o.portal_id) for o in failed1} == {("update", B), ("create", N)}
        assert set(baseline1) == {A, B}  # C and D left, A moved, B stayed
        assert baseline1[B] == baseline[B]

        # Second sync, portal now healthy: only B and N are sent.
        sent.clear()
        ops2, failed2, baseline2 = self._sync(
            dialog_mod, live, baseline1, make_client(fail=False)
        )
        assert {(o.kind, o.portal_id) for o in ops2} == {("update", B), ("create", N)}
        assert failed2 == []
        assert sorted(sent) == sorted([("update", B), ("create", N)])
        assert set(baseline2) == {A, B, N}

        # Third sync: nothing left to send.
        ops3, _failed3, _ = self._sync(dialog_mod, live, baseline2, make_client(False))
        assert ops3 == []


class TestPushLoopAndFinish:
    """The shipped loop records successes, and the dialog acts on them."""

    def _client(self, fail_ids: set[str]) -> Any:
        from gratisgis_client.errors import PortalError

        def update(**k: Any) -> None:
            if k["feature_id"] in fail_ids:
                raise PortalError("boom", status=500, body=None)

        return SimpleNamespace(features=SimpleNamespace(update=update))

    def _ops(self) -> list[Any]:
        from gratisgis_qgis.edit.sync import SyncOp

        return [
            SyncOp(kind="update", qgis_fid=i, portal_id=f"p{i}", properties={"k": 1})
            for i in range(3)
        ]

    def test_loop_records_what_landed_and_what_failed(
        self, dialog_mod: ModuleType
    ) -> None:
        ops = self._ops()
        out = dialog_mod.push_ops(
            self._client({"p1"}),
            ops,
            item_id="i",
            layer_id="l",
            base_heads={},
            is_canceled=lambda: False,
            set_progress=lambda _p: None,
        )
        assert [o.portal_id for o in out.succeeded] == ["p0", "p2"]
        assert [o.portal_id for o, _m in out.failures] == ["p1"]
        assert out.attempted == 3 and not out.cancelled

    def test_cancel_keeps_what_was_already_sent(self, dialog_mod: ModuleType) -> None:
        ops = self._ops()
        calls = {"n": 0}

        def cancelled() -> bool:
            calls["n"] += 1
            return calls["n"] > 1  # after the first op

        out = dialog_mod.push_ops(
            self._client(set()),
            ops,
            item_id="i",
            layer_id="l",
            base_heads={},
            is_canceled=cancelled,
            set_progress=lambda _p: None,
        )
        assert out.cancelled and out.attempted == 1
        assert [o.portal_id for o in out.succeeded] == ["p0"]

    def _dialog(self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Any:
        calls: list[tuple[str, Any]] = []
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        dlg._push_task = object()
        dlg._plan = None
        dlg._layer_combo = SimpleNamespace(setEnabled=lambda _v: None)
        dlg._connection_combo = SimpleNamespace(setEnabled=lambda _v: None)
        dlg._summary_label = SimpleNamespace(setText=lambda _t: None)
        dlg.accept = lambda: calls.append(("accept", None))  # type: ignore[method-assign]
        dlg._refresh_baseline_partial = (  # type: ignore[method-assign]
            lambda *a, **_k: calls.append(("partial", a[-1]))
        )
        dlg._refresh_baseline = lambda *a, **_k: calls.append(("full", None))  # type: ignore[method-assign]
        for name in ("warning", "information", "critical"):
            monkeypatch.setattr(
                dialog_mod.QMessageBox,
                name,
                staticmethod(lambda *_a: None),
                raising=False,
            )
        dlg._calls = calls
        return dlg

    def _finish(self, dlg: Any, dialog_mod: ModuleType, outcome: Any, is_clone: bool = True) -> None:
        dlg._finish_push(
            outcome,
            ops=self._ops(),
            ok_button=SimpleNamespace(setEnabled=lambda _v: None),
            is_clone=is_clone,
            gpkg_path="/tmp/c.gpkg" if is_clone else None,
            profile=None,
            layer=None,
            item_id="i",
            layer_id="l",
        )

    def test_a_partial_failure_moves_the_baseline_for_what_landed(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ops = self._ops()
        outcome = dialog_mod._PushOutcome(
            failures=[(ops[1], "boom")], attempted=3, cancelled=False, succeeded=[ops[0], ops[2]]
        )
        dlg = self._dialog(dialog_mod, monkeypatch)
        self._finish(dlg, dialog_mod, outcome)
        assert dlg._calls == [("partial", [ops[0], ops[2]])]

    def test_a_cancel_also_moves_it(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ops = self._ops()
        outcome = dialog_mod._PushOutcome(
            failures=[], attempted=1, cancelled=True, succeeded=[ops[0]]
        )
        dlg = self._dialog(dialog_mod, monkeypatch)
        self._finish(dlg, dialog_mod, outcome)
        assert dlg._calls == [("partial", [ops[0]])]

    def test_full_success_refreshes_everything_and_closes(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ops = self._ops()
        outcome = dialog_mod._PushOutcome(
            failures=[], attempted=3, cancelled=False, succeeded=ops
        )
        dlg = self._dialog(dialog_mod, monkeypatch)
        self._finish(dlg, dialog_mod, outcome)
        assert dlg._calls == [("full", None), ("accept", None)]

    def test_a_live_layer_has_no_baseline_to_move(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ops = self._ops()
        outcome = dialog_mod._PushOutcome(
            failures=[(ops[1], "boom")], attempted=3, cancelled=False, succeeded=[ops[0]]
        )
        dlg = self._dialog(dialog_mod, monkeypatch)
        self._finish(dlg, dialog_mod, outcome, is_clone=False)
        assert dlg._calls == []


class _FakeRestoreLayer:
    """Just enough of a clone layer to write ids into, all or nothing.

    Changes sit in an edit buffer until commit, like QGIS: ``saved`` only
    holds what was committed, and ``rollBack`` drops the buffer and leaves
    edit mode.
    """

    def __init__(
        self,
        field_names: list[str],
        *,
        commit_ok: bool = True,
        refuse_fid: int | None = None,
        raise_on_fid: int | None = None,
    ) -> None:
        self._fields = _FakeFields(field_names)
        self._commit_ok = commit_ok
        self._refuse_fid = refuse_fid
        self._raise_on_fid = raise_on_fid
        self.changed: list[tuple[int, int, str]] = []
        self.saved: list[tuple[int, int, str]] = []
        self.editing = False
        self.rolled_back = False
        self.commit_calls = 0

    def source(self) -> str:  # QGIS API name
        return "/tmp/t.gpkg|layername=piers"

    def fields(self) -> _FakeFields:  # QGIS API name
        return self._fields

    def startEditing(self) -> bool:  # QGIS API name
        self.editing = True
        return True

    def changeAttributeValue(self, fid: int, idx: int, value: str) -> bool:  # QGIS API name
        if fid == self._raise_on_fid:
            raise RuntimeError("provider error")
        if fid == self._refuse_fid:
            return False
        self.changed.append((fid, idx, value))
        return True

    def commitChanges(self) -> bool:  # QGIS API name
        self.commit_calls += 1
        if self._commit_ok:
            self.saved.extend(self.changed)
            self.changed = []
            self.editing = False
        return self._commit_ok

    def commitErrors(self) -> list[str]:  # QGIS API name
        return ["locked"]

    def rollBack(self) -> bool:  # QGIS API name
        self.rolled_back = True
        self.changed = []
        self.editing = False
        return True


class TestRestoreBlankedIds:
    """Issue #10, part 1: offer a blanked portal id back before syncing."""

    def _setup(
        self,
        dialog_mod: ModuleType,
        monkeypatch: pytest.MonkeyPatch,
        *,
        restores: dict[int, str],
        answer: str = "yes",
        commit_ok: bool = True,
    ) -> tuple[Any, _FakeRestoreLayer, list[str]]:
        sb = dialog_mod.QMessageBox
        sb.StandardButton = SimpleNamespace(Yes=1, No=2)
        shown: list[str] = []

        def note(_p: Any, title: str, *_a: Any) -> Any:
            shown.append(title)
            return sb.StandardButton.Yes if answer == "yes" else sb.StandardButton.No

        for name in ("information", "warning", "question"):
            monkeypatch.setattr(sb, name, staticmethod(note), raising=False)
        monkeypatch.setattr(dialog_mod, "read_clone_source", lambda _p: SimpleNamespace())
        monkeypatch.setattr(dialog_mod, "has_baseline", lambda _p: True)
        monkeypatch.setattr(dialog_mod, "read_baseline", lambda _p: {})
        monkeypatch.setattr(dialog_mod, "read_local_features", lambda _l: [])
        monkeypatch.setattr(dialog_mod, "find_restorable_ids", lambda _live, _b: restores)

        layer = _FakeRestoreLayer(["name", PORTAL_ID_PROPERTY], commit_ok=commit_ok)
        dlg = dialog_mod.PushEditsDialog.__new__(dialog_mod.PushEditsDialog)
        dlg.replanned = 0
        dlg._on_layer_changed = lambda: setattr(dlg, "replanned", dlg.replanned + 1)  # type: ignore[method-assign]
        return dlg, layer, shown

    def test_nothing_to_restore_asks_nothing(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dlg, layer, shown = self._setup(dialog_mod, monkeypatch, restores={})
        assert dlg._offer_id_restores(layer) is False
        assert shown == []
        assert layer.changed == []

    def test_yes_writes_the_ids_back_and_stops_to_show_the_new_list(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dlg, layer, shown = self._setup(dialog_mod, monkeypatch, restores={7: "gid-a"})
        assert dlg._offer_id_restores(layer) is True
        assert layer.saved == [(7, 1, "gid-a")]
        assert dlg.replanned == 1
        assert shown == ["Put the portal ids back?", "Ids restored"]

    def test_no_leaves_the_file_alone_and_carries_on(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dlg, layer, shown = self._setup(
            dialog_mod, monkeypatch, restores={7: "gid-a"}, answer="no"
        )
        assert dlg._offer_id_restores(layer) is False
        assert layer.changed == []
        assert dlg.replanned == 0
        assert shown == ["Put the portal ids back?"]

    def test_a_failed_write_rolls_back_and_sends_nothing(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dlg, layer, shown = self._setup(
            dialog_mod, monkeypatch, restores={7: "gid-a"}, commit_ok=False
        )
        assert dlg._offer_id_restores(layer) is True
        assert layer.rolled_back is True
        assert dlg.replanned == 0
        assert shown == ["Put the portal ids back?", "Ids not restored"]

    def test_a_layer_that_is_not_a_clone_is_skipped(
        self, dialog_mod: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dlg, layer, shown = self._setup(dialog_mod, monkeypatch, restores={7: "gid-a"})
        monkeypatch.setattr(dialog_mod, "read_clone_source", lambda _p: None)
        assert dlg._offer_id_restores(layer) is False
        assert shown == []

    def test_the_prompt_counts_and_names_what_is_lost(self, dialog_mod: ModuleType) -> None:
        one = dialog_mod.restore_ids_prompt(1)
        three = dialog_mod.restore_ids_prompt(3)
        assert one.startswith("1 feature has no portal id")
        assert three.startswith("3 features have no portal id")
        assert "photos and related records" in three

    def test_missing_id_column_writes_nothing(self, dialog_mod: ModuleType) -> None:
        layer = _FakeRestoreLayer(["name"])
        assert dialog_mod._write_portal_ids(layer, {7: "gid-a"}) is False
        assert layer.changed == []

    def test_a_row_that_cannot_be_changed_rolls_back_the_whole_write(
        self, dialog_mod: ModuleType
    ) -> None:
        layer = _FakeRestoreLayer([dialog_mod.PORTAL_ID_PROPERTY], refuse_fid=8)
        ids = {7: "gid-a", 8: "gid-b", 9: "gid-c"}
        assert dialog_mod._write_portal_ids(layer, ids) is False
        assert layer.rolled_back is True
        assert layer.commit_calls == 0
        assert layer.saved == []
        assert layer.editing is False

    def test_an_error_partway_rolls_back_and_leaves_edit_mode(
        self, dialog_mod: ModuleType
    ) -> None:
        layer = _FakeRestoreLayer([dialog_mod.PORTAL_ID_PROPERTY], raise_on_fid=8)
        ids = {7: "gid-a", 8: "gid-b", 9: "gid-c"}
        assert dialog_mod._write_portal_ids(layer, ids) is False
        assert layer.rolled_back is True
        assert layer.commit_calls == 0
        assert layer.saved == []
        assert layer.editing is False

    def test_all_ids_are_saved_together_when_every_row_changes(
        self, dialog_mod: ModuleType
    ) -> None:
        layer = _FakeRestoreLayer([dialog_mod.PORTAL_ID_PROPERTY])
        ids = {7: "gid-a", 8: "gid-b"}
        assert dialog_mod._write_portal_ids(layer, ids) is True
        assert [(fid, value) for fid, _idx, value in layer.saved] == [
            (7, "gid-a"),
            (8, "gid-b"),
        ]
        assert layer.rolled_back is False
        assert layer.editing is False
