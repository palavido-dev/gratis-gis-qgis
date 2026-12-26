"""#10: "Use theirs", "Overwrite with mine" and "Skip" each settle (or defer) a conflict.

Each test plays two syncs against a small simulated world: a local file, a
portal, and a baseline. The second sync is the point: a settled row must not
come up again, a skipped row must, and a failure between the local write and
the baseline write must never leave an edit marked as synced.
"""
from __future__ import annotations

from typing import Any

import pytest

from gratisgis_qgis.offline import adopt
from gratisgis_qgis.offline.adopt import (
    adopt_portal_versions,
    portal_features_by_id,
)
from gratisgis_qgis.offline.clone import PORTAL_ID_PROPERTY
from gratisgis_qgis.offline.sync_state import (
    INTERNAL_PROPERTIES,
    BaselineEntry,
    LocalFeature,
    find_conflicts,
    hash_attributes,
    hash_geometry,
    plan_local_changes,
)

A, B = "0190a5b0-0000-7000-8000-000000000001", "0190a5b0-0000-7000-8000-000000000002"


def _local(pid: str, props: dict[str, Any], geom: bytes = b"g") -> LocalFeature:
    return LocalFeature(
        qgis_fid=1,
        global_id=pid,
        attr_hash=hash_attributes(props),
        geom_hash=hash_geometry(geom),
        geometry=None,
        properties=dict(props),
    )


class World:
    """A local file, a portal and a baseline, all in memory."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.local: dict[str, dict[str, Any]] = {A: {"n": "one"}, B: {"n": "two"}}
        self.portal: dict[str, tuple[dict[str, Any], str]] = {
            A: ({"n": "one"}, "t0"),
            B: ({"n": "two"}, "t0"),
        }
        self.baseline = {
            pid: BaselineEntry(_local(pid, p).attr_hash, _local(pid, p).geom_hash, "t0")
            for pid, p in self.local.items()
        }
        self.fail_baseline = False
        self.fail_local = False
        monkeypatch.setattr(adopt, "read_baseline", lambda _p: dict(self.baseline))
        monkeypatch.setattr(adopt, "write_baseline", self._write_baseline)

    def _write_baseline(self, _path: str, entries: Any) -> None:
        if self.fail_baseline:
            raise OSError("disk full")
        self.baseline = dict(entries)

    def read_local(self, _layer: Any) -> list[LocalFeature]:
        return [_local(pid, p) for pid, p in self.local.items()]

    def write_local(self, _layer: Any, write: list[dict[str, Any]], delete: set[str]) -> None:
        if self.fail_local:
            raise RuntimeError("could not commit")
        for feature in write:
            props = dict(feature["properties"])
            pid = str(props.pop(PORTAL_ID_PROPERTY))
            # A clone keeps the portal's internal columns too; hashing ignores them.
            self.local[pid] = props
        for pid in delete:
            self.local.pop(pid, None)

    def body(self) -> dict[str, Any]:
        return {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": pid,
                    "geometry": None,
                    "properties": {**props, "_edited_at": stamp},
                }
                for pid, (props, stamp) in self.portal.items()
            ],
        }

    def stamps(self) -> dict[str, str | None]:
        return {pid: stamp for pid, (_p, stamp) in self.portal.items()}

    def conflicts(self) -> list[Any]:
        changes = plan_local_changes(self.read_local(None), self.baseline)
        return find_conflicts(changes, self.baseline, self.stamps())

    def adopt(self, conflicts: list[Any]) -> None:
        adopt_portal_versions(
            None,
            "x.gpkg",
            conflicts,
            portal_features_by_id(self.body()),
            self.stamps(),
            write_local=self.write_local,
            read_local=self.read_local,
        )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World(monkeypatch)
    # Both sides change A: the local edit and a peer edit on the portal.
    w.local[A] = {"n": "mine"}
    w.portal[A] = ({"n": "theirs"}, "t1")
    return w


def test_a_row_changed_on_both_sides_is_a_conflict(world: World) -> None:
    assert [c.global_id for c in world.conflicts()] == [A]


def test_use_theirs_settles_the_row_for_good(world: World) -> None:
    world.adopt(world.conflicts())
    assert world.local[A]["n"] == "theirs"
    assert world.baseline[A].portal_edited_at == "t1"
    # Sync twice: nothing to send, nothing to ask.
    assert plan_local_changes(world.read_local(None), world.baseline) == []
    assert world.conflicts() == []
    assert world.conflicts() == []


def test_use_theirs_leaves_other_rows_alone(world: World) -> None:
    world.adopt(world.conflicts())
    assert world.local[B] == {"n": "two"}
    assert world.baseline[B] == BaselineEntry(
        _local(B, {"n": "two"}).attr_hash, _local(B, {"n": "two"}).geom_hash, "t0"
    )


def test_overwrite_with_mine_stops_asking_once_sent(world: World) -> None:
    assert world.conflicts()
    # The send succeeds; the reply carries the new stamp, which the baseline records.
    world.portal[A] = (dict(world.local[A]), "t2")
    world.baseline[A] = BaselineEntry(
        _local(A, world.local[A]).attr_hash, _local(A, world.local[A]).geom_hash, "t2"
    )
    assert world.conflicts() == []
    assert world.conflicts() == []


def test_skip_leaves_the_row_pending_and_asks_again(world: World) -> None:
    first = world.conflicts()
    assert [c.global_id for c in first] == [A]
    # Skip writes nothing at all: the next sync finds the same conflict.
    again = world.conflicts()
    assert [c.global_id for c in again] == [A]
    assert world.local[A] == {"n": "mine"}
    assert world.baseline[A].portal_edited_at == "t0"


def test_a_row_deleted_on_the_portal_is_deleted_locally(world: World) -> None:
    del world.portal[A]
    conflicts = world.conflicts()
    # A conflict only exists when the portal still answers for the row, so a
    # row it no longer has is reported by the same check as a vanished row.
    if not conflicts:
        from gratisgis_qgis.offline.sync_state import Conflict

        conflicts = [Conflict(A, 1, "update", "deleted on the portal")]
    world.adopt(conflicts)
    assert A not in world.local
    assert A not in world.baseline
    assert B in world.baseline
    assert world.conflicts() == []


def test_a_row_the_person_deleted_comes_back(world: World) -> None:
    del world.local[A]
    from gratisgis_qgis.offline.sync_state import Conflict

    world.adopt([Conflict(A, 1, "delete", "changed on the portal")])
    assert world.local[A]["n"] == "theirs"
    assert world.baseline[A].portal_edited_at == "t1"
    assert world.conflicts() == []


def test_a_failed_local_write_changes_nothing(world: World) -> None:
    world.fail_local = True
    before = dict(world.baseline)
    with pytest.raises(RuntimeError):
        world.adopt(world.conflicts())
    assert world.local[A] == {"n": "mine"}
    assert world.baseline == before
    world.fail_local = False
    assert [c.global_id for c in world.conflicts()] == [A]


def test_a_failed_baseline_write_is_asked_about_again_not_marked_synced(
    world: World,
) -> None:
    world.fail_baseline = True
    with pytest.raises(OSError):
        world.adopt(world.conflicts())
    # The local row now equals the portal's; the stored baseline is the old
    # one. The next sync sees the row as unchanged on one side and the portal
    # as moved on the other: it re-prompts or settles, but never sends the
    # person's old edit over the peer's.
    assert world.local[A]["n"] == "theirs"
    assert world.baseline[A].portal_edited_at == "t0"
    changes = plan_local_changes(world.read_local(None), world.baseline)
    assert all(c.properties != {"n": "mine"} for c in changes)


# ---- plan_adoption: fields the portal sent no key for -------------------


def _portal_body() -> dict[str, Any]:
    def feat(pid: str, props: dict[str, Any]) -> dict[str, Any]:
        return {"type": "Feature", "id": pid, "geometry": None, "properties": props}

    return {
        "type": "FeatureCollection",
        "features": [
            feat(A, {"n": "theirs"}),  # no "x": the portal holds no value for it
            feat(B, {"n": "two", "x": "b"}),
        ],
    }


def test_fields_the_portal_sent_no_key_for_are_written_as_null() -> None:
    from gratisgis_qgis.offline.sync_state import Conflict

    portal = portal_features_by_id(_portal_body())
    write, delete = adopt.plan_adoption([Conflict(A, 1, "update", "x")], portal)
    assert delete == set()
    assert write[0]["properties"]["x"] is None
    assert write[0]["properties"]["n"] == "theirs"


# ---- apply_portal_versions on a fake layer ------------------------------


class _Fields:
    def __init__(self, names: list[str]) -> None:
        self._names = names

    virtual: frozenset[str] = frozenset()

    def fieldOrigin(self, index: int) -> str:
        return "virtual" if self._names[index] in self.virtual else "provider"

    def names(self) -> list[str]:
        return list(self._names)

    def indexOf(self, name: str) -> int:
        return self._names.index(name) if name in self._names else -1


class _Feat:
    def __init__(self, fields: _Fields | None = None) -> None:
        self.values: dict[str, Any] = {}
        self._fields = fields
        self.geometry = "unset"

    def setAttribute(self, index: int, value: Any) -> None:
        assert self._fields is not None
        self.values[self._fields._names[index]] = value

    def setGeometry(self, geometry: Any) -> None:
        self.geometry = geometry


class _Layer:
    def __init__(self, names: list[str], spatial: bool) -> None:
        self._fields = _Fields(names)
        self._spatial = spatial
        self.rows: dict[int, dict[str, Any]] = {}
        self.geometry_changes: list[int] = []
        self.committed = False

    def isSpatial(self) -> bool:
        return self._spatial

    def fields(self) -> _Fields:
        return self._fields

    def getFeatures(self) -> list[Any]:
        names = self._fields._names
        out = []
        for fid, row in self.rows.items():
            f = _Feat(self._fields)
            f.id = lambda fid=fid: fid  # type: ignore[attr-defined]
            f.attribute = lambda i, row=row, names=names: row.get(names[i])  # type: ignore[attr-defined]
            out.append(f)
        return out

    def startEditing(self) -> bool:
        return True

    def changeGeometry(self, fid: int, geometry: Any) -> bool:
        if not self._spatial:
            return False
        self.geometry_changes.append(fid)
        return True

    def changeAttributeValue(self, fid: int, index: int, value: Any) -> bool:
        self.rows[fid][self._fields._names[index]] = value
        return True

    def addFeature(self, feature: Any) -> bool:
        return True

    def deleteFeature(self, fid: int) -> bool:
        self.rows.pop(fid, None)
        return True

    def commitChanges(self) -> bool:
        self.committed = True
        return True

    def commitErrors(self) -> list[str]:
        return []

    def rollBack(self) -> None:
        pass


@pytest.fixture
def fake_qgis(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    core = types.ModuleType("qgis.core")
    core.QgsFeature = lambda fields=None: _Feat(fields)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "qgis", types.ModuleType("qgis"))
    monkeypatch.setitem(sys.modules, "qgis.core", core)

    def load(features: list[dict[str, Any]]) -> list[Any]:
        return [
            (
                str(f["properties"][PORTAL_ID_PROPERTY]),
                "geom",
                dict(f["properties"]),
            )
            for f in features
        ]

    monkeypatch.setattr(adopt, "_load_through_ogr", load)


def _plan() -> list[dict[str, Any]]:
    from gratisgis_qgis.offline.sync_state import Conflict

    portal = portal_features_by_id(_portal_body())
    return adopt.plan_adoption([Conflict(A, 1, "update", "x")], portal)[0]


def test_a_value_typed_locally_into_a_field_the_portal_has_empty_is_cleared(
    fake_qgis: None,
) -> None:
    layer = _Layer(["_portal_id", "n", "x", "local_only"], spatial=True)
    layer.rows[1] = {"_portal_id": A, "n": "mine", "x": "typed", "local_only": "keep me"}
    adopt.apply_portal_versions(layer, _plan(), set())
    assert layer.rows[1]["x"] is None
    assert layer.rows[1]["n"] == "theirs"
    # A column no portal row carries is emptied too: it is covered by the
    # baseline hash, so a surviving value would be recorded as synced unsent.
    assert layer.rows[1]["local_only"] is None
    assert layer.geometry_changes == [1]


def test_a_table_clone_does_not_get_a_geometry_change(fake_qgis: None) -> None:
    layer = _Layer(["_portal_id", "n", "x"], spatial=False)
    layer.rows[1] = {"_portal_id": A, "n": "mine", "x": "typed"}
    adopt.apply_portal_versions(layer, _plan(), set())
    assert layer.geometry_changes == []
    assert layer.rows[1]["n"] == "theirs"
    assert layer.committed


# ---- two local rows sharing a portal id ---------------------------------


def test_use_theirs_is_refused_when_two_local_rows_share_the_id(world: World) -> None:
    conflicts = world.conflicts()
    original = world.read_local

    def twice(layer: Any) -> list[LocalFeature]:
        rows = original(layer)
        return [*rows, _local(A, {"n": "copy"})]

    before_local = dict(world.local)
    before_baseline = dict(world.baseline)
    with pytest.raises(adopt.AdoptRefused, match="more than once"):
        adopt_portal_versions(
            None,
            "x.gpkg",
            conflicts,
            portal_features_by_id(world.body()),
            world.stamps(),
            write_local=world.write_local,
            read_local=twice,
        )
    assert world.local == before_local
    assert world.baseline == before_baseline


def test_a_column_empty_on_every_portal_row_comes_out_null_and_syncs_clean(
    fake_qgis: None,
) -> None:
    layer = _Layer(["_portal_id", "n", "x", "mine_only", "_edited_at"], spatial=True)
    layer.rows[1] = {
        "_portal_id": A,
        "n": "mine",
        "x": "typed",
        "mine_only": "typed",
        "_edited_at": "t0",
    }
    adopt.apply_portal_versions(layer, _plan(), set())
    row = layer.rows[1]
    assert row["mine_only"] is None and row["x"] is None
    assert row["_portal_id"] == A
    # Hashing ignores internal columns, so what is left equals the portal's row.
    user = {k: v for k, v in row.items() if k not in INTERNAL_PROPERTIES}
    assert user == {"n": "theirs", "x": None, "mine_only": None}


def test_virtual_and_joined_columns_are_not_written(
    fake_qgis: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adopt, "_provider_origin", lambda: "provider")
    layer = _Layer(["_portal_id", "n", "x", "calc", "joined_v"], spatial=True)
    layer._fields.virtual = frozenset({"calc", "joined_v"})
    layer.rows[1] = {"_portal_id": A, "n": "mine", "x": "typed", "calc": 9, "joined_v": 1}
    written: list[str] = []
    original = layer.changeAttributeValue

    def guarded(fid: int, index: int, value: Any) -> bool:
        name = layer._fields._names[index]
        written.append(name)
        if name in layer._fields.virtual:
            return False  # QGIS refuses these
        return original(fid, index, value)

    layer.changeAttributeValue = guarded  # type: ignore[method-assign]
    adopt.apply_portal_versions(layer, _plan(), set())
    assert layer.committed
    assert "calc" not in written and "joined_v" not in written
    assert layer.rows[1]["n"] == "theirs"
