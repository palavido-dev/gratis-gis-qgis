# SPDX-License-Identifier: AGPL-3.0-or-later
"""The baseline after a sync is built from what was sent (#10, part 2).

It used to be rebuilt from the local file and a download taken after the
writes. A peer's edit that landed between our write and that download was
recorded as already known, so it was never flagged as a conflict later.
Now a sent update takes the stamp its own reply carried, a create takes
the post-send download (nobody else could have edited an id the portal had
never seen), and every feature that was not sent keeps its stored entry.
"""
from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any, Literal

import pytest

from gratisgis_client.endpoints.features import UpdateResult
from gratisgis_qgis.edit.sync import EditedFeature, SyncOp
from gratisgis_qgis.offline.sync_state import (
    BaselineEntry,
    LocalFeature,
    find_conflicts,
)
from tests.plugin.test_push_edits_ids import dialog_mod  # noqa: F401  (fixture)

A, B, C, N = (f"0190a5b0-0000-7000-8000-00000000000{i}" for i in (1, 2, 3, 4))


def _entry(tag: str, stamp: str | None = "t0") -> BaselineEntry:
    return BaselineEntry(attr_hash=tag, geom_hash=tag, portal_edited_at=stamp)


def _feat(gid: str | None, tag: str) -> LocalFeature:
    return LocalFeature(
        qgis_fid=1,
        global_id=gid,
        attr_hash=tag,
        geom_hash=tag,
        geometry={"type": "Point", "coordinates": [0, 0]},
        properties={"k": tag},
    )


def _op(kind: Literal["create", "update", "delete"], gid: str) -> SyncOp:
    return SyncOp(kind=kind, portal_id=gid, qgis_fid=1, geometry=None, properties={})


def test_a_peer_edit_during_the_sync_is_still_a_conflict_afterwards(
    dialog_mod: ModuleType,  # noqa: F811
) -> None:
    baseline = {A: _entry("a0")}
    # We updated A (reply stamp t1); then a peer edited A (download shows t2).
    after = dialog_mod.baseline_after_sync(
        baseline,
        [_feat(A, "a1")],
        [_op("update", A)],
        {A: "t1"},
        {A: "t2"},
    )
    assert after[A].portal_edited_at == "t1"
    assert after[A].attr_hash == "a1"
    # The next sync finds the portal at t2 and says so.
    change = EditedFeature(
        kind="update", portal_id=A, qgis_fid=1, geometry=None, properties={}
    )
    conflicts = find_conflicts([change], after, {A: "t2"})
    assert [c.global_id for c in conflicts] == [A]


def test_features_that_were_not_sent_keep_their_stored_entry(
    dialog_mod: ModuleType,  # noqa: F811
) -> None:
    baseline = {A: _entry("a0"), B: _entry("b0", "t0")}
    after = dialog_mod.baseline_after_sync(
        baseline,
        [_feat(A, "a1"), _feat(B, "b0")],
        [_op("update", A)],
        {A: "t1"},
        {A: "t1", B: "t9"},  # a peer edited B during the sync
    )
    assert after[B] == baseline[B]
    assert after[B].portal_edited_at == "t0"


def test_a_create_takes_the_stamp_from_the_download(
    dialog_mod: ModuleType,  # noqa: F811
) -> None:
    after = dialog_mod.baseline_after_sync(
        {}, [_feat(N, "n1")], [_op("create", N)], {}, {N: "t5"}
    )
    assert after[N] == _entry("n1", "t5")


def test_an_update_whose_reply_had_no_stamp_records_none_not_the_download(
    dialog_mod: ModuleType,  # noqa: F811
) -> None:
    after = dialog_mod.baseline_after_sync(
        {A: _entry("a0")},
        [_feat(A, "a1")],
        [_op("update", A)],
        {A: None},
        {A: "t2"},
    )
    assert after[A].portal_edited_at is None
    change = EditedFeature(
        kind="update", portal_id=A, qgis_fid=1, geometry=None, properties={}
    )
    # Nothing to compare against, so no invented conflict.
    assert find_conflicts([change], after, {A: "t2"}) == []


def test_a_delete_leaves_the_baseline(dialog_mod: ModuleType) -> None:  # noqa: F811
    after = dialog_mod.baseline_after_sync(
        {A: _entry("a0"), B: _entry("b0")}, [_feat(B, "b0")], [_op("delete", A)], {}, {}
    )
    assert set(after) == {B}


def test_an_untracked_local_id_is_recorded_on_a_full_sync_only(
    dialog_mod: ModuleType,  # noqa: F811
) -> None:
    local = [_feat(C, "c1")]
    full = dialog_mod.baseline_after_sync({}, local, [], {}, {C: "t3"})
    assert full[C] == _entry("c1", "t3")
    partial = dialog_mod.baseline_after_sync(
        {}, local, [], {}, {C: "t3"}, record_untracked=False
    )
    assert C not in partial


def test_push_ops_collects_the_stamp_each_update_reply_carries(
    dialog_mod: ModuleType,  # noqa: F811
) -> None:
    def update(**kwargs: Any) -> UpdateResult:
        stamp = "t1" if kwargs["feature_id"] == A else None
        props = {"_edited_at": stamp} if stamp else {}
        return UpdateResult(id=kwargs["feature_id"], properties=props)

    client = SimpleNamespace(features=SimpleNamespace(update=update))
    outcome = dialog_mod.push_ops(
        client,
        [_op("update", A), _op("update", B)],
        item_id="i",
        layer_id="l",
        base_heads={},
        is_canceled=lambda: False,
        set_progress=lambda _p: None,
    )
    assert outcome.written_stamps == {A: "t1", B: None}


def test_an_update_reply_reports_its_stamp() -> None:
    assert UpdateResult(id=A, properties={"_edited_at": "t1"}).edited_at == "t1"
    assert UpdateResult(id=A).edited_at is None


@pytest.mark.parametrize("kind", ["create", "delete"])
def test_creates_and_deletes_record_no_reply_stamp(
    dialog_mod: ModuleType, kind: Literal["create", "delete"]  # noqa: F811
) -> None:
    from gratisgis_client.endpoints.features import AppendResult

    client = SimpleNamespace(
        features=SimpleNamespace(
            append=lambda **_k: AppendResult(inserted=1, global_ids=[N]),
            delete=lambda **_k: None,
        )
    )
    outcome = dialog_mod.push_ops(
        client,
        [_op(kind, N)],
        item_id="i",
        layer_id="l",
        base_heads={},
        is_canceled=lambda: False,
        set_progress=lambda _p: None,
    )
    assert outcome.written_stamps == {}
