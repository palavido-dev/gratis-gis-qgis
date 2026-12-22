# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the offline-clone helpers (Phase 7)."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from gratisgis_qgis.browser.uris import PortalLayerRef
from gratisgis_qgis.offline.clone import (
    CLONE_SOURCE_FIELDS,
    CLONE_SOURCE_TABLE,
    CloneTarget,
    CloneValidationIssue,
    clone_timestamp,
    make_target,
    normalize_feature_collection,
    read_clone_source,
    safe_write_path,
    source_targets_file,
    validate_clone_target,
)


class TestSafeWritePath:
    def test_success_promotes_temp_into_place(self, tmp_path: Path) -> None:
        final = tmp_path / "clone.gpkg"
        with safe_write_path(str(final)) as tmp:
            Path(tmp).write_bytes(b"new bytes")
        assert final.read_bytes() == b"new bytes"
        # No .part leftovers once promoted.
        assert list(tmp_path.glob("*.part")) == []

    def test_temp_lives_beside_the_target(self, tmp_path: Path) -> None:
        # Staging inside a temp DIRECTORY in the target's folder, not a
        # temp FILE beside it: same filesystem either way (so the final
        # replace is an atomic rename), but the yielded path does not
        # exist yet and keeps the real extension, both of which OGR
        # needs to create a GeoPackage there at all.
        final = tmp_path / "clone.gpkg"
        with safe_write_path(str(final)) as tmp:
            assert Path(tmp).name == "clone.gpkg"
            assert not Path(tmp).exists()
            assert Path(tmp).parent.parent == tmp_path
            Path(tmp).write_bytes(b"x")
        assert final.read_bytes() == b"x"
        # No staging directory left behind.
        assert list(tmp_path.iterdir()) == [final]

    def test_failure_preserves_existing_target(self, tmp_path: Path) -> None:
        # The defect this exists for: the old flow unlinked the
        # user's previous clone BEFORE writing, so a failed write
        # destroyed it. Now the target must survive untouched.
        final = tmp_path / "clone.gpkg"
        final.write_bytes(b"previous clone, possibly edited")
        with (
            pytest.raises(RuntimeError, match="writer exploded"),
            safe_write_path(str(final)) as tmp,
        ):
            Path(tmp).write_bytes(b"partial garbage")
            raise RuntimeError("writer exploded")
        assert final.read_bytes() == b"previous clone, possibly edited"
        # And the partial temp file is cleaned up.
        assert list(tmp_path.glob("*.part")) == []

    def test_failure_with_no_existing_target_leaves_nothing(
        self, tmp_path: Path
    ) -> None:
        final = tmp_path / "clone.gpkg"
        with pytest.raises(RuntimeError), safe_write_path(str(final)):
            raise RuntimeError("boom")
        assert not final.exists()
        assert list(tmp_path.iterdir()) == []

    def test_a_failed_promote_still_cleans_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The promote itself can fail: on Windows, replacing a file
        # another program holds open is refused. Cleanup used to run
        # only on the two paths that had been thought of, so a refused
        # overwrite left a hidden staging directory behind in the
        # user's chosen folder, every single time.
        final = tmp_path / "clone.gpkg"
        final.write_bytes(b"previous clone")

        def refuse(src: str, dst: str) -> None:
            raise PermissionError(5, "Access is denied")

        monkeypatch.setattr("os.replace", refuse)
        with pytest.raises(PermissionError), safe_write_path(str(final)) as tmp:
            Path(tmp).write_bytes(b"new bytes")

        assert final.read_bytes() == b"previous clone"
        assert list(tmp_path.iterdir()) == [final]


class TestSourceTargetsFile:
    """Matching a QGIS layer source to a file on disk.

    Used to find the layers holding the destination open, which is what
    makes an overwrite possible on Windows at all.
    """

    def test_matches_an_ogr_source_with_a_layername(self, tmp_path: Path) -> None:
        gpkg = tmp_path / "clone.gpkg"
        assert source_targets_file(f"{gpkg}|layername=clone", str(gpkg))

    def test_matches_with_further_pipe_options(self, tmp_path: Path) -> None:
        gpkg = tmp_path / "clone.gpkg"
        assert source_targets_file(
            f"{gpkg}|layername=clone|geometrytype=Polygon", str(gpkg)
        )

    def test_matches_a_bare_path(self, tmp_path: Path) -> None:
        gpkg = tmp_path / "clone.gpkg"
        assert source_targets_file(str(gpkg), str(gpkg))

    def test_matches_across_separator_and_case_differences(
        self, tmp_path: Path
    ) -> None:
        # QGIS reports forward slashes; a Windows user's chosen
        # directory arrives with backslashes and possibly a different
        # drive-letter case. Same file.
        gpkg = tmp_path / "clone.gpkg"
        source = str(gpkg).replace("\\", "/")
        assert source_targets_file(source, str(gpkg))

    def test_does_not_match_a_different_file(self, tmp_path: Path) -> None:
        assert not source_targets_file(
            f"{tmp_path / 'other.gpkg'}|layername=clone",
            str(tmp_path / "clone.gpkg"),
        )

    def test_does_not_match_a_sibling_with_a_prefix_name(
        self, tmp_path: Path
    ) -> None:
        # A plain "startswith" would call these the same file.
        assert not source_targets_file(
            f"{tmp_path / 'clone.gpkg.bak'}", str(tmp_path / "clone.gpkg")
        )

    @pytest.mark.parametrize(
        ("source", "path"),
        [("", "/tmp/clone.gpkg"), ("/tmp/clone.gpkg", ""), ("|layername=x", "/tmp/c")],
    )
    def test_empty_inputs_never_match(self, source: str, path: str) -> None:
        assert not source_targets_file(source, path)

    def test_a_remote_source_does_not_match(self, tmp_path: Path) -> None:
        # Vector tiles and OAPIF layers go through here too.
        assert not source_targets_file(
            "type=xyz&url=https://portal.example/tiles/{z}/{y}/{x}",
            str(tmp_path / "clone.gpkg"),
        )


class TestMakeTarget:
    def test_sanitizes_title_to_safe_filename(self) -> None:
        # Filenames have to survive a round-trip across Windows /
        # macOS / Linux. Strip punctuation, lowercase, collapse runs.
        t = make_target(
            directory="/tmp",
            item_title="My Parcels (West Virginia)!",
            layer_id="parcels",
        )
        assert t.file_name == "my_parcels_west_virginia"
        assert t.gpkg_path == os.path.join("/tmp", "my_parcels_west_virginia.gpkg")

    def test_falls_back_to_layer_id_when_title_is_empty(self) -> None:
        # An untitled portal item should still produce a writable
        # path; using the layer_id keeps it discoverable to the user.
        t = make_target(directory="/tmp", item_title="", layer_id="roads")
        assert "clone_roads" in t.file_name

    def test_falls_back_to_clone_layer_when_both_are_empty(self) -> None:
        t = make_target(directory="/tmp", item_title="", layer_id="")
        assert t.file_name == "clone_layer"

    def test_prefixes_leading_digit(self) -> None:
        # Filenames can start with digits but GeoPackage layer names
        # inferred from filenames inherit the SQL-identifier rule, so
        # we prefix to keep both safe.
        t = make_target(directory="/tmp", item_title="2024 Parcels", layer_id="x")
        assert t.file_name.startswith("clone_") or t.file_name[0].isalpha()

    def test_caps_filename_length(self) -> None:
        long_title = "a" * 200
        t = make_target(directory="/tmp", item_title=long_title, layer_id="x")
        # The stem alone shouldn't blow Windows's path budget for
        # the typical "C:\Users\<name>\Documents\GIS\" prefix.
        assert len(t.file_name) <= 80


class TestNormalizeFeatureCollection:
    def test_passes_clean_collection_through(self) -> None:
        body = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [0, 0]},
                    "properties": {"name": "X"},
                }
            ],
        }
        out = normalize_feature_collection(body)
        assert out["type"] == "FeatureCollection"
        assert len(out["features"]) == 1
        assert out["features"][0]["properties"]["name"] == "X"

    def test_non_dict_body_yields_empty_collection(self) -> None:
        # An upstream proxy injecting a string body would otherwise
        # crash the GeoPackage writer on .get(); shielding here keeps
        # the dialog from collapsing on a single network hiccup.
        assert normalize_feature_collection("nope") == {
            "type": "FeatureCollection",
            "features": [],
        }
        assert normalize_feature_collection(None) == {
            "type": "FeatureCollection",
            "features": [],
        }

    def test_missing_features_key_yields_empty_collection(self) -> None:
        out = normalize_feature_collection({"type": "FeatureCollection"})
        assert out["features"] == []

    def test_malformed_feature_is_dropped(self) -> None:
        # One bad row should NOT take down the whole clone; drop
        # the bad ones and let the user see N-1 features locally.
        body = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "geometry": None, "properties": {"a": 1}},
                "not-a-feature",
                {"type": "NotFeature", "geometry": None},
                {"type": "Feature", "geometry": None, "properties": {"a": 2}},
            ],
        }
        out = normalize_feature_collection(body)
        assert len(out["features"]) == 2
        assert [f["properties"]["a"] for f in out["features"]] == [1, 2]


class TestPortalIdNormalization:
    def test_feature_id_moves_into_portal_id_property(self) -> None:
        # The portal's per-feature id collides with QGIS's auto-
        # assigned fid when written to GeoPackage. Move it under
        # _portal_id so the round-trip stays lossless and the
        # push-edits flow can still find the portal id later.
        body = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": "abc-123",
                    "geometry": {"type": "Point", "coordinates": [0, 0]},
                    "properties": {"name": "X"},
                }
            ],
        }
        out = normalize_feature_collection(body)
        props = out["features"][0]["properties"]
        assert props["_portal_id"] == "abc-123"
        assert props["name"] == "X"

    def test_id_in_properties_also_gets_moved(self) -> None:
        body = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": None,
                    "properties": {"id": "p1", "name": "X"},
                }
            ],
        }
        out = normalize_feature_collection(body)
        props = out["features"][0]["properties"]
        assert props["_portal_id"] == "p1"
        # Source alias is removed so a re-clone doesn't double-write.
        assert "id" not in props
        assert props["name"] == "X"

    def test_feature_without_id_has_no_portal_id(self) -> None:
        body = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": None,
                    "properties": {"name": "X"},
                }
            ],
        }
        out = normalize_feature_collection(body)
        assert "_portal_id" not in out["features"][0]["properties"]

    @pytest.mark.parametrize("alias", ["fid", "feature_id", "featureId"])
    def test_alias_columns_become_portal_id(self, alias: str) -> None:
        body = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": None,
                    "properties": {alias: "x"},
                }
            ],
        }
        out = normalize_feature_collection(body)
        props = out["features"][0]["properties"]
        assert props["_portal_id"] == "x"


class TestValidateCloneTarget:
    def test_existing_writable_directory_passes(self, tmp_path: Path) -> None:
        target = CloneTarget(directory=str(tmp_path), file_name="x")
        issues = validate_clone_target(target)
        # tmp_path is writable; no errors. No warnings either because
        # the file doesn't exist yet.
        assert issues == []

    def test_missing_directory_is_an_error(self) -> None:
        target = CloneTarget(directory="/nonexistent/path/xyz", file_name="x")
        issues = validate_clone_target(target)
        assert any(i.is_error and i.code == "directory-missing" for i in issues)

    def test_empty_directory_is_an_error(self) -> None:
        target = CloneTarget(directory="", file_name="x")
        issues = validate_clone_target(target)
        assert any(i.is_error and i.code == "no-directory" for i in issues)

    def test_existing_file_warns_about_overwrite(self, tmp_path: Path) -> None:
        # Pre-create the target file; the dialog can decide whether
        # to ask for confirmation based on this warning.
        (tmp_path / "x.gpkg").write_text("")
        target = CloneTarget(directory=str(tmp_path), file_name="x")
        issues = validate_clone_target(target)
        warns = [i for i in issues if i.code == "target-exists"]
        assert len(warns) == 1
        assert warns[0].severity == "warning"


def _write_source_row(
    path: Path, values: tuple[str, ...], data_table: str = "trails"
) -> None:
    """Put a clone-origin row into a GeoPackage-shaped SQLite file.

    A GeoPackage is a SQLite database and the origin table is a plain
    attribute table, so this is the same storage the QGIS writer
    produces. Column names come from the shared constant, so a rename
    on the writing side cannot leave this passing against a stale one.
    """
    conn = sqlite3.connect(str(path))
    try:
        columns = ", ".join(f'"{name}" TEXT' for name in CLONE_SOURCE_FIELDS)
        placeholders = ", ".join("?" for _ in CLONE_SOURCE_FIELDS)
        conn.execute(f'CREATE TABLE "{CLONE_SOURCE_TABLE}" ({columns})')
        conn.execute(
            f'INSERT INTO "{CLONE_SOURCE_TABLE}" VALUES ({placeholders})',
            (*values, data_table),
        )
        conn.commit()
    finally:
        conn.close()


class TestReadCloneSource:
    """Recovering which portal layer a clone came from.

    Without this the push-edits dialog can never offer an offline
    clone back to its origin, which is the whole point of writing the
    origin into the container in the first place.
    """

    def test_round_trips_the_recorded_origin(self, tmp_path: Path) -> None:
        gpkg = tmp_path / "trails.gpkg"
        _write_source_row(
            gpkg,
            ("https://portal.example", "item-1", "trails", clone_timestamp()),
        )
        assert read_clone_source(str(gpkg)) == PortalLayerRef(
            portal_url="https://portal.example", item_id="item-1", layer_id="trails"
        )

    def test_geopackage_without_the_table_is_not_a_clone(
        self, tmp_path: Path
    ) -> None:
        # The common case: an unrelated GeoPackage in the user's
        # project. Quiet and negative, never an exception.
        gpkg = tmp_path / "survey.gpkg"
        sqlite3.connect(str(gpkg)).close()
        assert read_clone_source(str(gpkg)) is None

    def test_missing_file_returns_none_and_creates_nothing(
        self, tmp_path: Path
    ) -> None:
        # Read-only open matters here: a probe must never leave an
        # empty database behind at a path the user never had.
        missing = tmp_path / "nope.gpkg"
        assert read_clone_source(str(missing)) is None
        assert not missing.exists()

    def test_non_sqlite_file_returns_none(self, tmp_path: Path) -> None:
        junk = tmp_path / "notes.gpkg"
        junk.write_text("this is not a database")
        assert read_clone_source(str(junk)) is None

    def test_empty_path_returns_none(self) -> None:
        assert read_clone_source("") is None

    def test_blank_ids_are_not_a_usable_origin(self, tmp_path: Path) -> None:
        # A half-written row would otherwise resolve to a push aimed at
        # an empty item id, which the portal answers with a 404 the
        # user cannot interpret.
        gpkg = tmp_path / "broken.gpkg"
        _write_source_row(gpkg, ("https://portal.example", "item-1", "", "now"))
        assert read_clone_source(str(gpkg)) is None


class TestCloneTimestamp:
    def test_is_iso_8601_utc(self) -> None:
        from datetime import datetime, timezone

        stamp = clone_timestamp()
        parsed = datetime.fromisoformat(stamp)
        assert parsed.tzinfo is not None
        assert parsed.utcoffset() == timezone.utc.utcoffset(None)


class TestCloneValidationIssue:
    def test_is_error_flag(self) -> None:
        assert CloneValidationIssue("error", "x", "m").is_error
        assert not CloneValidationIssue("warning", "x", "m").is_error


class TestSqlLiteralsStayInSync:
    """The static SQL must agree with the identifier constants.

    The statements were turned into plain literals because the QGIS
    plugin repository's security scan blocks string-built queries
    (B608), even though every identifier here is a module constant.
    These tests take over the anti-drift job the f-strings were
    doing: rename a table or reorder a field tuple and the literal
    fails here instead of at a user's GeoPackage.
    """

    def test_clone_source_select(self) -> None:
        from gratisgis_qgis.offline import clone

        columns = ", ".join(
            f'"{n}"' for n in clone.CLONE_SOURCE_FIELDS[:3]
        )
        expected = (
            f"SELECT {columns} "
            f'FROM "{clone.CLONE_SOURCE_TABLE}" LIMIT 1'
        )
        assert expected == clone._SQL_READ_CLONE_SOURCE

    def test_baseline_statements(self) -> None:
        from gratisgis_qgis.offline import clone
        from gratisgis_qgis.offline.sync_state import (
            BASELINE_FIELDS,
            BASELINE_TABLE,
        )

        columns = ", ".join(f'"{n}" TEXT' for n in BASELINE_FIELDS)
        placeholders = ", ".join("?" for _ in BASELINE_FIELDS)
        select_columns = ", ".join(f'"{n}"' for n in BASELINE_FIELDS)
        assert (
            f'DROP TABLE IF EXISTS "{BASELINE_TABLE}"'
        ) == clone._SQL_DROP_BASELINE
        assert (
            f'CREATE TABLE "{BASELINE_TABLE}" ({columns})'
        ) == clone._SQL_CREATE_BASELINE
        assert (
            f'INSERT INTO "{BASELINE_TABLE}" VALUES ({placeholders})'
        ) == clone._SQL_INSERT_BASELINE
        assert (
            f'SELECT {select_columns} FROM "{BASELINE_TABLE}"'
        ) == clone._SQL_READ_BASELINE


class TestWhichTableIsTheCloneData:
    """Only the table the clone was written into can be synced."""

    def _gpkg(self, path: Path, tables: dict[str, list[str]], recorded: str | None) -> str:
        import sqlite3

        conn = sqlite3.connect(str(path))
        try:
            for name, cols in tables.items():
                cols_sql = ", ".join(f'"{c}" TEXT' for c in cols)
                conn.execute(f'CREATE TABLE "{name}" ({cols_sql})')
            if recorded is not None:
                conn.execute(
                    'CREATE TABLE "gratisgis_source" ("portal_url" TEXT, '
                    '"item_id" TEXT, "layer_id" TEXT, "cloned_at" TEXT, '
                    '"data_table" TEXT)'
                )
                conn.execute(
                    'INSERT INTO "gratisgis_source" VALUES ("u","i","l","t",?)',
                    (recorded,),
                )
            else:
                conn.execute(
                    'CREATE TABLE "gratisgis_source" ("portal_url" TEXT, '
                    '"item_id" TEXT, "layer_id" TEXT, "cloned_at" TEXT)'
                )
                conn.execute(
                    'INSERT INTO "gratisgis_source" VALUES ("u","i","l","t")'
                )
            conn.execute('CREATE TABLE "gratisgis_baseline" ("global_id" TEXT)')
            conn.commit()
        finally:
            conn.close()
        return str(path)

    def test_only_the_recorded_table_is_accepted(self, tmp_path: Path) -> None:
        from gratisgis_qgis.offline.clone import is_clone_data_table

        gpkg = self._gpkg(
            tmp_path / "a.gpkg",
            {"trails": ["_portal_id", "n"], "trails_clip": ["_portal_id", "n"]},
            recorded="trails",
        )
        assert is_clone_data_table(gpkg, "trails")
        assert is_clone_data_table(gpkg, "TRAILS")
        assert not is_clone_data_table(gpkg, "trails_clip")
        assert not is_clone_data_table(gpkg, "gratisgis_baseline")

    def test_older_clone_with_one_candidate_is_accepted(self, tmp_path: Path) -> None:
        from gratisgis_qgis.offline.clone import is_clone_data_table

        gpkg = self._gpkg(tmp_path / "b.gpkg", {"trails": ["_portal_id"]}, recorded=None)
        assert is_clone_data_table(gpkg, "trails")
        assert not is_clone_data_table(gpkg, "gratisgis_source")

    def test_older_clone_with_a_clip_beside_it_is_refused(self, tmp_path: Path) -> None:
        from gratisgis_qgis.offline.clone import is_clone_data_table

        gpkg = self._gpkg(
            tmp_path / "c.gpkg",
            {"trails": ["_portal_id"], "trails_clip": ["_portal_id"]},
            recorded=None,
        )
        assert not is_clone_data_table(gpkg, "trails")
        assert not is_clone_data_table(gpkg, "trails_clip")
