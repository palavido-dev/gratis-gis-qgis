# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offering a blanked portal id back to its row (issue #10, part 1).

If a row's ``_portal_id`` is blanked (field calculator, Refactor fields,
a pasted feature), Sync reads it as a new feature and the original as a
delete. Sent as planned, that deletes the portal feature and recreates
it, losing its id, photos and related records.

``find_restorable_ids`` pairs such a row with the id it lost, but only
when the pairing is certain: same geometry, and exactly one candidate
on each side. Anything else stays the create and delete it was.
"""
from __future__ import annotations

from gratisgis_qgis.offline.sync_state import (
    BaselineEntry,
    LocalFeature,
    find_restorable_ids,
    plan_local_changes,
)

_A = "01a00350-f0c5-71b6-9aea-1b5088dc676a"
_B = "01a00350-f0c5-71b6-9aea-1b5088dc676b"
_C = "01a00350-f0c5-71b6-9aea-1b5088dc676c"


def _row(
    fid: int,
    global_id: str | None,
    *,
    attr_hash: str = "attrs",
    geom_hash: str = "geom-a",
) -> LocalFeature:
    return LocalFeature(
        qgis_fid=fid,
        global_id=global_id,
        attr_hash=attr_hash,
        geom_hash=geom_hash,
        geometry={"type": "Point", "coordinates": [0, 0]},
        properties={"_portal_id": global_id, "name": "pier"},
    )


def _entry(geom_hash: str = "geom-a", attr_hash: str = "attrs") -> BaselineEntry:
    return BaselineEntry(attr_hash=attr_hash, geom_hash=geom_hash)


def _apply(live: list[LocalFeature], restores: dict[int, str]) -> list[LocalFeature]:
    """What the dialog does on Yes: write each restored id into its row."""
    return [
        _row(
            row.qgis_fid or 0,
            restores.get(row.qgis_fid or -1, row.global_id),
            attr_hash=row.attr_hash,
            geom_hash=row.geom_hash,
        )
        for row in live
    ]


class TestBlankedIdIsOffered:
    def test_a_blanked_id_is_paired_with_the_id_it_lost(self) -> None:
        live = [_row(1, None)]
        assert find_restorable_ids(live, {_A: _entry()}) == {1: _A}

    def test_an_empty_string_counts_as_blank(self) -> None:
        live = [_row(1, "")]
        assert find_restorable_ids(live, {_A: _entry()}) == {1: _A}

    def test_untouched_rows_do_not_get_in_the_way(self) -> None:
        live = [_row(1, _B, geom_hash="geom-b"), _row(2, None)]
        baseline = {_A: _entry(), _B: _entry("geom-b")}
        assert find_restorable_ids(live, baseline) == {2: _A}

    def test_once_restored_an_unedited_row_plans_nothing(self) -> None:
        live = [_row(1, None)]
        baseline = {_A: _entry()}
        restored = _apply(live, find_restorable_ids(live, baseline))
        assert plan_local_changes(restored, baseline) == []

    def test_without_the_restore_it_is_a_delete_and_a_create(self) -> None:
        kinds = sorted(c.kind for c in plan_local_changes([_row(1, None)], {_A: _entry()}))
        assert kinds == ["create", "delete"]


class TestBlankedAndEdited:
    def test_attributes_are_not_compared(self) -> None:
        live = [_row(1, None, attr_hash="edited")]
        assert find_restorable_ids(live, {_A: _entry()}) == {1: _A}

    def test_once_restored_it_plans_as_one_update(self) -> None:
        live = [_row(1, None, attr_hash="edited")]
        baseline = {_A: _entry()}
        changes = plan_local_changes(_apply(live, find_restorable_ids(live, baseline)), baseline)
        assert [(c.kind, c.portal_id) for c in changes] == [("update", _A)]


class TestNoMatchStaysACreate:
    def test_a_new_row_with_its_own_geometry_is_not_offered(self) -> None:
        live = [_row(1, _A), _row(2, None, geom_hash="geom-new")]
        assert find_restorable_ids(live, {_A: _entry()}) == {}

    def test_a_deleted_feature_with_no_blank_row_is_not_offered(self) -> None:
        assert find_restorable_ids([], {_A: _entry()}) == {}

    def test_an_id_still_carried_by_a_row_is_not_offered(self) -> None:
        # A copy of an existing feature with its id cleared: the
        # original is still there, so nothing would be deleted.
        live = [_row(1, _A), _row(2, None)]
        assert find_restorable_ids(live, {_A: _entry()}) == {}

    def test_rows_without_geometry_are_never_matched(self) -> None:
        live = [_row(1, None, geom_hash="")]
        assert find_restorable_ids(live, {_A: _entry(geom_hash="")}) == {}

    def test_a_row_without_a_fid_is_not_offered(self) -> None:
        live = [
            LocalFeature(qgis_fid=None, global_id=None, attr_hash="attrs", geom_hash="geom-a")
        ]
        assert find_restorable_ids(live, {_A: _entry()}) == {}


class TestAmbiguousMatchIsNotGuessed:
    def test_two_missing_ids_with_the_same_geometry(self) -> None:
        live = [_row(1, None)]
        baseline = {_A: _entry(), _B: _entry()}
        assert find_restorable_ids(live, baseline) == {}

    def test_two_blank_rows_with_the_same_geometry(self) -> None:
        live = [_row(1, None), _row(2, None)]
        assert find_restorable_ids(live, {_A: _entry()}) == {}

    def test_an_ambiguous_pair_does_not_block_a_certain_one(self) -> None:
        live = [_row(1, None), _row(2, None), _row(3, None, geom_hash="geom-c")]
        baseline = {_A: _entry(), _B: _entry(), _C: _entry("geom-c")}
        assert find_restorable_ids(live, baseline) == {3: _C}
