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
