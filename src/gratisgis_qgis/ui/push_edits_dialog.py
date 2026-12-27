# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send an offline clone's changes back to the portal.

The dialog lists the project layers that have somewhere to send
changes to, works out what changed, checks whether anyone else moved
the same features, and sends the result one call at a time.

Where "what changed" comes from depends on the layer, and the split is
forced by what each kind of layer is:

  - An **offline clone** is a GeoPackage this plugin wrote, carrying a
    baseline of how every feature looked when it was cloned. The
    difference between the file and that baseline is the pending work.
    That makes it durable: it survives saving, closing QGIS, reopening
    next week, even being emailed to someone else, because it is all
    inside the one file.
  - A **live OAPIF layer** has no local file to baseline against, so
    QGIS's pending edit buffer is the only record that exists. That
    path keeps its original behaviour, and its original limitation.

The clone path deliberately reads SAVED state only. The first version
of this dialog read the edit buffer for everything, which was wrong in
a way that mattered: it meant edits were invisible unless left unsaved
(so the ordinary habit of saving through a long session broke it), and
it made it possible to push and then answer "discard" in QGIS, leaving
the portal holding changes the local file never had with nothing aware
the two had diverged.

Conflicts are detected, not merged. Before sending, the portal is read
back and each feature's ``_edited_at`` compared against the value
recorded at clone time; anything that moved on both sides is named and
the user picks a side. That is the honest limit of what is possible:
the portal accepts no version token on a write and has no
compare-and-set, so nothing can make the write itself conditional. A
merge UI would imply a safety the server cannot provide.

Sending goes through the portal's REST CRUD rather than QGIS's own
Save Edits because not every portal exposes WFS-T through the OAPIF
provider.

The module name is historical; it predates this being a sync rather
than a one-way push.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qgis.core import (  # type: ignore[import-not-found]
    QgsFeature,
    QgsProject,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt  # type: ignore[import-not-found]
from qgis.PyQt.QtWidgets import (  # type: ignore[import-not-found]
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from gratisgis_client.client import GratisGISClient
from gratisgis_client.endpoints.features import FeatureIn
from gratisgis_client.errors import ConflictError, NotFoundError

from ..browser.uris import PortalLayerRef, parse_oapif_layer_source
from ..edit.sync import (
    EditedFeature,
    SyncOp,
    SyncPlan,
    build_sync_plan,
    summarize_plan,
)
from ..log import get_logger
from ..offline.adopt import AdoptRefused, adopt_portal_versions, portal_features_by_id
from ..offline.clone import (
    CLONE_SOURCE_TABLE,
    PORTAL_ID_PROPERTY,
    has_baseline,
    is_clone_data_table,
    read_baseline,
    read_clone_source,
    write_baseline,
)
from ..offline.reader import (
    baseline_from_features,
    portal_edited_stamps,
    portal_observation_ids,
    read_local_features,
)
from ..offline.sync_state import (
    BASELINE_TABLE,
    BaselineEntry,
    Conflict,
    LocalFeature,
    find_conflicts,
    find_restorable_ids,
    plan_local_changes,
    temporal_iso,
)
from ..portal import can_edit_item, get_client
from ..settings import ConnectionStore
from ..tasks import TaskHandle, format_error, run_in_task

if TYPE_CHECKING:
    from qgis.gui import QgisInterface  # type: ignore[import-not-found]

_log = get_logger(__name__)

# Property names that may carry the portal feature uuid on a row.
# The clone flow's canonical column comes first (it is also the one
# the post-push write-back fills for created features); the rest are
# the id spellings the OAPIF provider / GeoJSON responses have used.
_PORTAL_ID_FIELDS = (PORTAL_ID_PROPERTY, "featureId", "feature_id", "id", "fid_portal")

# Shown when nothing in the project can be synced. Naming the fix is
# the point: the Browser tree hands out vector-tile layers for spatial
# data, which QGIS cannot edit at all, so a user staring at a portal
# layer in their Layers panel has no way to guess why this dialog
# claims there is nothing to send.
_NO_PUSHABLE_LAYERS = (
    "Nothing in this project can be synced. A layer added from the "
    "Browser tree draws as vector tiles, which are read only in QGIS. "
    "Use 'Clone layer for offline use...' on it first, then edit the "
    "offline copy and sync that."
)


def _set_sync_enabled(dialog: Any, enabled: bool) -> None:
    """Grey the Sync button while no layer is chosen."""
    buttons = getattr(dialog, "_buttons", None)
    if buttons is not None:
        buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(enabled)


class PushEditsDialog(QDialog):
    """Modal driving the push-edits flow."""

    def __init__(
        self,
        iface: QgisInterface,
        parent: QWidget | None = None,
        preselect_layer_id: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sync layer with GratisGIS")
        self.setMinimumWidth(560)
        self._iface = iface
        #: The layer that was right-clicked, opened first in the Layer list.
        self._preselect_layer_id = preselect_layer_id
        self._store = ConnectionStore()
        self._plan: SyncPlan | None = None
        self._target_item_id: str | None = None
        self._target_layer_id: str | None = None
        self._target_profile_name: str | None = None
        self._push_task = None
        #: feature id -> head _observation_id from the conflict check's download.
        self._base_heads: dict[str, str] = {}
        # The portal's features and stamps from the conflict check, kept for "Use theirs".
        self._portal_features: dict[str, dict[str, Any]] = {}
        self._portal_stamps: dict[str, str | None] = {}

        self._layer_combo = QComboBox()
        self._populate_layer_combo()
        self._connection_combo = QComboBox()
        self._populate_connection_combo()
        self._layer_combo.currentIndexChanged.connect(self._on_layer_changed)

        form = QFormLayout()
        form.addRow("Layer:", self._layer_combo)
        form.addRow("Portal:", self._connection_combo)

        self._summary_label = QLabel("")
        self._ops_list = QListWidget()
        self._skipped_list = QListWidget()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Sync")
        buttons.accepted.connect(self._on_push)
        buttons.rejected.connect(self.reject)
        self._buttons = buttons

        root = QVBoxLayout()
        root.addLayout(form)
        root.addWidget(self._summary_label)
        root.addWidget(QLabel("Changes to send:"))
        root.addWidget(self._ops_list, 2)
        root.addWidget(QLabel("Skipped:"))
        root.addWidget(self._skipped_list, 1)
        root.addWidget(buttons)
        self.setLayout(root)

        self._on_layer_changed()

    # ----- Setup -----

    def _populate_layer_combo(self) -> None:
        # Only show layers we can actually push: a live OAPIF layer,
        # or an offline clone that recorded where it came from.
        # isinstance covers both QGIS 3 (where layer.type() returns
        # QgsMapLayer.VectorLayer as int) and QGIS 4 (where it
        # returns Qgis.LayerType.Vector).
        project = QgsProject.instance()
        chosen: int | None = None
        for layer_id, layer in project.mapLayers().items():
            if not isinstance(layer, QgsVectorLayer):
                continue
            if _resolve_push_target(layer) is None:
                continue
            self._layer_combo.addItem(layer.name(), userData=layer_id)
            if layer_id == getattr(self, "_preselect_layer_id", None):
                chosen = self._layer_combo.count() - 1
        if self._layer_combo.count() == 0:
            self._layer_combo.addItem("(no editable portal layers in project)", None)
            self._layer_combo.setEnabled(False)
        elif chosen is not None:
            self._layer_combo.setCurrentIndex(chosen)
        elif getattr(self, "_preselect_layer_id", None) is not None:
            # A layer was right-clicked but it cannot be synced (a shapefile, a
            # layer from elsewhere). Opening quietly on another layer would let
            # someone press Sync on a layer they did not mean, so select nothing
            # and say why.
            clicked = project.mapLayers().get(self._preselect_layer_id)
            name = clicked.name() if clicked is not None else "That layer"
            self._unsyncable_note = (
                f"{name} isn't a GratisGIS layer or an offline copy, so it can't "
                "be synced. Pick a layer from the list."
            )
            self._layer_combo.insertItem(0, "(pick a layer to sync)", None)
            self._layer_combo.setCurrentIndex(0)

    def _populate_connection_combo(self) -> None:
        for name in self._store.list_names():
            profile = self._store.get(name)
            if profile is None or not profile.is_discovered:
                continue
            self._connection_combo.addItem(profile.display_label, userData=name)
        if self._connection_combo.count() == 0:
            self._connection_combo.addItem("(no signed-in connections)", None)
            self._connection_combo.setEnabled(False)

    # ----- Plan-build path -----

    def _on_layer_changed(self) -> None:
        self._plan = None
        self._ops_list.clear()
        self._skipped_list.clear()
        self._summary_label.setText("")

        layer = self._selected_layer()
        _set_sync_enabled(self, layer is not None)
        if layer is None:
            if not self._layer_combo.isEnabled():
                self._summary_label.setText(_NO_PUSHABLE_LAYERS)
            else:
                self._summary_label.setText(getattr(self, "_unsyncable_note", ""))
            return
        ref = _resolve_push_target(layer)
        if ref is None:
            self._summary_label.setText(_NO_PUSHABLE_LAYERS)
            return
        self._target_item_id = ref.item_id
        self._target_layer_id = ref.layer_id

        edits, note = _collect_changes(layer)
        if note:
            self._summary_label.setText(note)
            return
        plan = build_sync_plan(edits)
        self._plan = plan
        self._render_plan(plan)

    def _render_plan(self, plan: SyncPlan) -> None:
        self._summary_label.setText(summarize_plan(plan))
        for op in plan.ops:
            label = self._render_op(op)
            row = QListWidgetItem(label)
            row.setFlags(row.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self._ops_list.addItem(row)
        for s in plan.skipped:
            row = QListWidgetItem(f"qgis-fid {s.qgis_fid}: {s.reason}")
            row.setFlags(row.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self._skipped_list.addItem(row)

    @staticmethod
    def _render_op(op: SyncOp) -> str:
        if op.kind == "create":
            geom = "with geom" if op.geometry else "no geom"
            return f"CREATE (qgis fid {op.qgis_fid}, {geom})"
        if op.kind == "update":
            parts: list[str] = []
            if op.geometry is not None:
                parts.append("geom")
            if op.properties:
                parts.append(f"{len(op.properties)} attr(s)")
            return f"UPDATE portal id {op.portal_id} ({', '.join(parts) or 'no-op'})"
        if op.kind == "delete":
            return f"DELETE portal id {op.portal_id}"
        return f"? {op.kind}"

    def _selected_layer(self) -> QgsVectorLayer | None:
        layer_id = self._layer_combo.currentData()
        if not layer_id:
            return None
        layer = QgsProject.instance().mapLayer(layer_id)
        return layer if isinstance(layer, QgsVectorLayer) else None

    # ----- Execute path -----

    def _on_push(self) -> None:
        if self._plan is None or not self._plan.ops:
            QMessageBox.information(
                self,
                "Nothing to push",
                "No portal-pushable operations in the selected layer's edit buffer.",
            )
            return
        profile_name = self._connection_combo.currentData()
        if not profile_name:
            QMessageBox.warning(
                self, "No connection selected", "Pick a signed-in connection."
            )
            return
        if not self._target_item_id or not self._target_layer_id:
            QMessageBox.critical(
                self,
                "Target unresolved",
                "Could not resolve the portal item from the layer source.",
            )
            return
        profile = self._store.get(profile_name)
        if profile is None or not profile.is_discovered:
            QMessageBox.warning(self, "Connection not ready", "Sign in first.")
            return
        self._target_profile_name = profile_name

        # Before anything is stamped, compared or sent: a view-only user
        # gets one clear message, not a conflict dialog followed by one
        # identical failure per change. One quick request, like the
        # conflict check below; an unknown answer never blocks.
        if can_edit_item(profile, self._target_item_id) is False:
            QMessageBox.warning(
                self,
                "You cannot edit this layer",
                "You can view this layer but not edit it, so nothing was "
                "sent. Ask the layer's owner for edit access.",
            )
            return

        # Last line of defence for the clone's own tables and for a
        # filtered layer, whichever way the dialog was reached.
        sync_layer = self._selected_layer()
        if sync_layer is not None and not self._safe_to_send(sync_layer):
            return

        # Before any id is minted: a row whose portal id was blanked
        # would otherwise be stamped with a NEW id below and sent as a
        # create, with the feature it was planned as a delete.
        if sync_layer is not None and self._offer_id_restores(sync_layer):
            return

        ok_button = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_button.setEnabled(False)
        self._layer_combo.setEnabled(False)
        self._connection_combo.setEnabled(False)

        # Snapshot everything the worker needs; the ops are pure data
        # so the whole loop runs in ONE task with per-op progress and
        # a working cancel. One call still equals one op server-side.
        # The layer reference is captured on the GUI thread for the
        # post-push id write-back, which also runs on the GUI thread.
        ops = list(self._plan.ops)
        item_id = self._target_item_id
        layer_id = self._target_layer_id
        layer = self._selected_layer()
        gpkg_path = _gpkg_path_from_source(layer.source()) if layer else None
        is_clone = bool(gpkg_path) and read_clone_source(gpkg_path or "") is not None

        if is_clone and gpkg_path:
            # Record every minted id locally BEFORE anything is sent.
            # If the run dies halfway, or a response is lost, the ids
            # are already in the file, so re-syncing resends the same
            # ids and the portal's dedupe turns the retry into a no-op
            # instead of a duplicate row. Doing this afterwards would
            # make a lost response indistinguishable from a rejection.
            if not _stamp_minted_ids(layer, ops):
                QMessageBox.critical(
                    self,
                    "Could not prepare the sync",
                    "The new features could not be given their ids in the "
                    "local file, so sending them now could create "
                    "duplicates on a retry. Nothing was sent.",
                )
                ok_button.setEnabled(True)
                self._layer_combo.setEnabled(True)
                self._connection_combo.setEnabled(True)
                return

            self._base_heads = {}
            conflicts = self._check_conflicts(profile, ops, item_id, layer_id, gpkg_path)
            if conflicts is None:
                ok_button.setEnabled(True)
                self._layer_combo.setEnabled(True)
                self._connection_combo.setEnabled(True)
                return
            if conflicts:
                ops = self._resolve_conflicts(ops, conflicts)
                if ops is None:
                    ok_button.setEnabled(True)
                    self._layer_combo.setEnabled(True)
                    self._connection_combo.setEnabled(True)
                    return
                if not ops:
                    QMessageBox.information(
                        self,
                        "Nothing left to send",
                        "Every change you had was in conflict and none "
                        "of them was sent.",
                    )
                    ok_button.setEnabled(True)
                    self._layer_combo.setEnabled(True)
                    self._connection_combo.setEnabled(True)
                    return

        heads = dict(self._base_heads)

        def push_all(handle: TaskHandle) -> _PushOutcome:
            return push_ops(
                get_client(profile),
                ops,
                item_id=item_id,
                layer_id=layer_id,
                base_heads=heads,
                is_canceled=handle.is_canceled,
                set_progress=handle.set_progress,
            )

        def done(outcome: _PushOutcome) -> None:
            self._finish_push(
                outcome,
                ops=ops,
                ok_button=ok_button,
                is_clone=is_clone,
                gpkg_path=gpkg_path,
                profile=profile,
                layer=layer,
                item_id=item_id,
                layer_id=layer_id,
            )

        def failed(exc: BaseException) -> None:  # pragma: no cover - defensive
            self._push_task = None
            _log.error("push failed", exc_info=exc)
            ok_button.setEnabled(True)
            self._layer_combo.setEnabled(True)
            self._connection_combo.setEnabled(True)
            QMessageBox.critical(self, "Sync failed", format_error(exc))

        def progress(pct: float) -> None:
            done_ops = round(pct * len(ops) / 100.0)
            self._summary_label.setText(
                f"Pushing operation {min(done_ops + 1, len(ops))} of {len(ops)}..."
            )

        self._summary_label.setText(f"Pushing operation 1 of {len(ops)}...")
        self._push_task = run_in_task(
            "GratisGIS: push edits", push_all, done, failed, on_progress=progress
        )

    # ----- Conflicts -----

    def _offer_id_restores(self, layer: QgsVectorLayer) -> bool:
        """Offer blanked portal ids back to their rows (issue #10).

        Returns True when ids were put back, in which case the change
        list has been rebuilt and the caller must stop: the person
        should see the corrected list before anything is sent. Returns
        False to carry on with the sync as planned, which is also what
        happens when the offer is declined or nothing matches.
        """
        gpkg_path = _gpkg_path_from_source(layer.source())
        if (
            gpkg_path is None
            or read_clone_source(gpkg_path) is None
            or not has_baseline(gpkg_path)
        ):
            return False
        restores = find_restorable_ids(read_local_features(layer), read_baseline(gpkg_path))
        if not restores:
            return False

        answer = QMessageBox.question(
            self,
            "Put the portal ids back?",
            restore_ids_prompt(len(restores)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False

        if not _write_portal_ids(layer, restores):
            QMessageBox.warning(
                self,
                "Ids not restored",
                "The original ids could not be written into the local "
                "file. Nothing was sent. You can sync anyway, but those "
                "features will be deleted on the portal and created "
                "again.",
            )
            return True

        self._on_layer_changed()
        QMessageBox.information(
            self,
            "Ids restored",
            "The original ids are back. Check the updated change list, "
            "then press Sync again.",
        )
        return True

    def _safe_to_send(self, layer: QgsVectorLayer) -> bool:
        """Refuse what could wipe the portal layer; confirm big deletes."""
        source = layer.source()
        if _is_internal_clone_table(source):
            QMessageBox.critical(
                self,
                "This is not the layer's data",
                "This table is the plugin's own bookkeeping for the clone. "
                "Syncing it would delete the portal layer's features. "
                "Nothing was sent. Pick the layer's data table instead.",
            )
            return False
        gpkg_path = _gpkg_path_from_source(source)
        is_clone = bool(gpkg_path) and read_clone_source(gpkg_path or "") is not None
        if not is_clone or not gpkg_path:
            return True
        if not _has_portal_id_column(layer) or not is_clone_data_table(
            gpkg_path, _layer_name_from_source(source)
        ):
            QMessageBox.critical(
                self,
                "This is not the layer's data",
                "Only the table the layer was cloned into can be synced. "
                "This one could be a subset or a copy, and syncing it would "
                "delete everything it leaves out. Nothing was sent. If this "
                "is an older clone, clone the layer again to sync it.",
            )
            return False
        try:
            subset = layer.subsetString()
        except Exception:
            subset = ""
        if subset:
            QMessageBox.warning(
                self,
                "The layer has a filter",
                "A filter hides some features, and syncing would treat the "
                "hidden ones as deleted. Clear the layer's filter, then sync "
                "again. Nothing was sent.",
            )
            return False
        warning = mass_delete_warning(
            self._plan.ops if self._plan else [], len(read_baseline(gpkg_path))
        )
        if warning is not None:
            answer = QMessageBox.question(
                self,
                "Delete most of the layer?",
                warning,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        return True

    def _check_conflicts(self, profile, ops, item_id, layer_id, gpkg_path):
        """Ask the portal whether anything moved under us.

        Returns the conflicts (possibly empty), or None if the check
        itself failed and the user chose not to continue.

        Run synchronously, unlike the push loop, because it is one
        request and its answer decides whether the push happens at
        all. Doing it in the background would mean either blocking the
        dialog anyway or letting the user press Sync twice.
        """
        try:
            body = get_client(profile).features.download_geojson(
                item_id=item_id, layer_id=layer_id
            )
            stamps = portal_edited_stamps(body)
            self._base_heads = portal_observation_ids(body)
            self._portal_features = portal_features_by_id(body)
            self._portal_stamps = stamps
        except Exception as e:
            _log.exception("conflict check failed")
            answer = QMessageBox.question(
                self,
                "Could not check the portal",
                "The portal could not be read to check whether anyone else "
                f"changed these features.\n\n{format_error(e)}\n\n"
                "Send your changes anyway?",
            )
            return [] if answer == QMessageBox.StandardButton.Yes else None

        changes = [
            EditedFeature(
                kind=op.kind,
                portal_id=op.portal_id,
                qgis_fid=op.qgis_fid,
                geometry=op.geometry,
                properties=op.properties,
            )
            for op in ops
        ]
        return find_conflicts(changes, read_baseline(gpkg_path), stamps)

    def _resolve_conflicts(self, ops, conflicts):
        """Let the user decide what happens to conflicting rows.

        Returns the ops to send, or None to abandon the sync.

        Three choices, and no merge. Naming the rows and letting the
        user pick a side keeps the dialog honest; a field-by-field
        merge is not offered.

        - Overwrite with mine: the change is sent, replacing the
          portal's. Only the change shown is replaced; every write
          carries the version the conflict check read, so anything
          newer is refused instead of replaced.
        - Use theirs: the person's own edit is dropped, the portal's
          version is written into the local file and recorded as the
          baseline, so the row is settled and will not come up again.
        - Skip for now: the rows are not sent and stay changed here,
          so the next sync asks about them again.

        Cancel is the default button, because "Use theirs" throws
        away work.
        """
        detail = conflict_summary(conflicts)

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Changed on the portal too")
        box.setText(
            f"{len(conflicts)} of your changes affect features that someone "
            "else has changed on the portal since you cloned them."
        )
        box.setInformativeText(
            f"{detail}\n\nThere is no way to merge the two automatically. "
            "Overwrite with mine replaces the portal's version. Use theirs "
            "replaces everything in those features with the portal's "
            "version, including any columns you added yourself, and throws "
            "away your change. Skip for now sends everything else and leaves those "
            "features unsent; you will be asked about them again next time."
        )
        keep_mine = box.addButton("Overwrite with mine", QMessageBox.ButtonRole.DestructiveRole)
        use_theirs = box.addButton(
            "Use theirs (discard my change)", QMessageBox.ButtonRole.DestructiveRole
        )
        skip = box.addButton("Skip for now, send the rest", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()

        clicked = box.clickedButton()
        if clicked is keep_mine:
            # The versions come from the same download that showed the
            # conflict, so they already include the change the user just
            # agreed to replace. Keep them: anything newer than that
            # still gets refused instead of silently overwritten.
            return ops
        if clicked is use_theirs:
            if not self._adopt_theirs(conflicts):
                return None
            return ops_without_conflicts(ops, conflicts)
        if clicked is skip:
            return ops_without_conflicts(ops, conflicts)
        return None

    def _adopt_theirs(self, conflicts) -> bool:
        """Write the portal's versions locally; False if that failed."""
        layer = self._selected_layer()
        gpkg_path = _gpkg_path_from_source(layer.source()) if layer else None
        if layer is None or not gpkg_path:
            return False
        try:
            adopt_portal_versions(
                layer, gpkg_path, conflicts, self._portal_features, self._portal_stamps
            )
        except AdoptRefused as e:
            QMessageBox.warning(self, "Cannot use the portal's versions", str(e))
            return False
        except Exception as e:
            _log.exception("could not take the portal's versions")
            QMessageBox.critical(
                self,
                "Could not use the portal's versions",
                "Your local file was not fully updated, so nothing was sent. "
                f"Try again.\n\n{format_error(e)}",
            )
            return False
        return True

    def _refresh_baseline(
        self,
        profile,
        layer,
        gpkg_path,
        item_id,
        layer_id,
        succeeded=None,
        written_stamps=None,
    ):
        """Re-record the clone's baseline after a successful sync.

        Without this every change would be sent again on the next sync:
        the baseline still describes the pre-edit state, so the same
        rows keep reading as changed. Best-effort, and loudly logged if
        it fails, because a stale baseline costs a duplicate send that
        the portal's dedupe absorbs, whereas failing the whole sync
        after the changes have landed would be worse.

        Only what was sent moves (see ``baseline_after_sync``). Every
        other feature keeps the entry it had, so a peer's edit that landed
        during the sync is still noticed on the next one, instead of being
        recorded as already known.
        """
        try:
            layer.reload()
            body = get_client(profile).features.download_geojson(
                item_id=item_id, layer_id=layer_id
            )
            write_baseline(
                gpkg_path,
                baseline_after_sync(
                    read_baseline(gpkg_path),
                    read_local_features(layer),
                    succeeded or [],
                    written_stamps or {},
                    portal_edited_stamps(body),
                ),
            )
        except Exception:
            _log.exception("could not refresh the clone baseline")

    def _finish_push(
        self,
        outcome: _PushOutcome,
        *,
        ops: list[SyncOp],
        ok_button: Any,
        is_clone: bool,
        gpkg_path: str | None,
        profile: Any,
        layer: Any,
        item_id: str,
        layer_id: str,
    ) -> None:
        """What happens when the push task hands back its outcome.

        A method rather than a closure so a test can drive it: whether a
        partly failed sync moves the baseline for what landed is decided
        here, and nothing else would notice if this stopped doing it.
        """
        self._push_task = None
        ok_button.setEnabled(True)
        self._layer_combo.setEnabled(True)
        self._connection_combo.setEnabled(True)
        # Before anything else: stamp the portal-assigned ids on
        # the pushed creates so a re-push updates instead of
        # duplicating. Best-effort; layers without the column
        # just log.
        _write_back_created_ids(layer, outcome.created_ids)
        self._summary_label.setText(summarize_plan(self._plan) if self._plan else "")
        if (outcome.cancelled or outcome.failures) and is_clone and gpkg_path:
            # Part of the plan landed. Move the baseline for exactly
            # those changes so the next sync does not resend them
            # (or try to delete what is already gone), and leave the
            # failed ones pending.
            self._refresh_baseline_partial(
                profile,
                layer,
                gpkg_path,
                item_id,
                layer_id,
                outcome.succeeded,
                written_stamps=outcome.written_stamps,
            )
        if outcome.cancelled:
            QMessageBox.warning(
                self,
                "Sync cancelled",
                f"Stopped after {outcome.attempted} of {len(ops)} operations. "
                f"Operations already sent are on the portal; "
                f"{len(outcome.failures)} of them failed.",
            )
            return
        if outcome.failures:
            details = "\n".join(
                f"- {f[0].kind} {f[0].portal_id or '(new)'}: {f[1]}"
                for f in outcome.failures
            )
            QMessageBox.warning(
                self,
                "Some operations failed",
                f"{len(outcome.failures)} of {len(ops)} operations failed.\n\n"
                f"Details:\n{details}",
            )
            return
        if is_clone and gpkg_path:
            # Only now is the local copy in step with the portal,
            # so only now may the baseline move. Doing it before
            # the send, or after a partial one, would mark unsent
            # work as already synced and lose it silently.
            self._refresh_baseline(
                profile,
                layer,
                gpkg_path,
                item_id,
                layer_id,
                succeeded=outcome.succeeded,
                written_stamps=outcome.written_stamps,
            )
        QMessageBox.information(
            self,
            "Synced",
            f"{len(ops)} change(s) sent to the portal.",
        )
        self.accept()

    def _refresh_baseline_partial(
        self,
        profile,
        layer,
        gpkg_path,
        item_id,
        layer_id,
        succeeded,
        written_stamps=None,
    ):
        """Record only the changes the portal accepted.

        Starts from the stored baseline, drops deleted features, and
        takes the current local state for created and updated ones.
        Anything that failed keeps its old entry (or none), so it still
        reads as a change next time. Best-effort and logged, like the
        full refresh.
        """
        if not succeeded:
            return
        try:
            layer.reload()
            body = get_client(profile).features.download_geojson(
                item_id=item_id, layer_id=layer_id
            )
            write_baseline(
                gpkg_path,
                baseline_after_sync(
                    read_baseline(gpkg_path),
                    read_local_features(layer),
                    succeeded,
                    written_stamps or {},
                    portal_edited_stamps(body),
                    record_untracked=False,
                ),
            )
        except Exception:
            _log.exception("could not refresh the clone baseline after a partial sync")

    def reject(self) -> None:  # Qt override
        # Cancel button / Esc / window close during a push: stop the
        # op loop at the next boundary rather than letting it finish
        # headless behind a closed dialog.
        if self._push_task is not None:
            self._push_task.cancel()
        super().reject()


# -----------------------------------------------------------
# Which project layers can be pushed
# -----------------------------------------------------------


#: How many conflicting rows to name before summarising the rest.
#:
#: Enough to recognise what happened, few enough that the dialog stays
#: readable. A list of 400 rows in a message box is a wall the user
#: dismisses without reading, which is the opposite of the point.
CONFLICT_DETAIL_LIMIT = 10


def restore_ids_prompt(count: int) -> str:
    """The question asked before blanked portal ids are put back."""
    if count == 1:
        lead = (
            "1 feature has no portal id but has exactly the same shape as "
            "a feature this sync would delete."
        )
    else:
        lead = (
            f"{count} features have no portal id but have exactly the same "
            "shape as features this sync would delete."
        )
    return (
        f"{lead} This usually means the id was cleared, for example by "
        "the field calculator, Refactor fields or a paste.\n\n"
        "Put the original ids back? If you don't, Sync will delete those "
        "features on the portal and create new ones, which loses their "
        "ids, photos and related records."
    )


def conflict_summary(
    conflicts: list[Conflict], limit: int = CONFLICT_DETAIL_LIMIT
) -> str:
    """The bulleted list of conflicting rows shown to the user.

    Split out of the message box so the truncation can be tested. It is
    the sort of thing that reads as cosmetic and is not: a user
    deciding whether to overwrite someone else's work is deciding from
    this text, and silently showing ten of four hundred conflicts would
    make a large collision look like a small one.
    """
    lines = [f"- {c.detail}" for c in conflicts[:limit]]
    remaining = len(conflicts) - limit
    if remaining > 0:
        lines.append(f"- and {remaining} more")
    return "\n".join(lines)


def ops_without_conflicts(
    ops: list[SyncOp], conflicts: list[Conflict]
) -> list[SyncOp]:
    """The ops to send when the user chooses to keep the portal's copy.

    Drops exactly the conflicting features and keeps everything else,
    which is the whole meaning of "skip those, send the rest". Getting
    it wrong in either direction is silent: drop too much and the
    user's other edits never arrive, drop too little and the overwrite
    they declined happens anyway.
    """
    conflicted = {c.global_id for c in conflicts}
    return [op for op in ops if op.portal_id not in conflicted]


def _resolve_push_target(layer: QgsVectorLayer) -> PortalLayerRef | None:
    """Resolve the portal layer a project layer's edits belong to.

    Two shapes qualify, and the asymmetry with the clone dialog is
    deliberate:

      - a live OAPIF layer, which QGIS can put into edit mode;
      - an offline clone, which is an ordinary GeoPackage on disk
        carrying the origin table the clone flow wrote.

    Vector-tile layers are excluded even though they are portal
    layers, because QGIS treats vector tiles as a read-only
    rendering format: they have no edit buffer, so listing one here
    could only ever produce an empty plan.
    """
    source = layer.source()
    ref = parse_oapif_layer_source(source)
    if ref is not None:
        return ref
    gpkg_path = _gpkg_path_from_source(source)
    if gpkg_path is None:
        return None
    if _is_internal_clone_table(source):
        return None
    ref = read_clone_source(gpkg_path)
    if ref is None:
        return None
    # A clone's data table always carries the portal-id column. The
    # plugin's own bookkeeping tables (and anything renamed to look
    # like data) do not, and syncing one of them reads as "every
    # feature was deleted".
    if not _has_portal_id_column(layer):
        return None
    if not is_clone_data_table(gpkg_path, _layer_name_from_source(source)):
        return None
    return ref


def _layer_name_from_source(source: str) -> str | None:
    """The table name in an OGR source (``path.gpkg|layername=<name>``)."""
    for part in (source or "").split("|")[1:]:
        key, _, value = part.partition("=")
        if key.strip().lower() == "layername":
            return value.strip() or None
    return None


def _is_internal_clone_table(source: str) -> bool:
    """True for the tables a clone keeps for itself, never user data.

    QGIS lists every table in a GeoPackage when the file is added
    through Add Vector Layer, so the plugin's ``gratisgis_source`` and
    ``gratisgis_baseline`` show up as layers. Syncing either one would
    compare it with the baseline and plan to delete the whole layer.
    """
    name = _layer_name_from_source(source)
    return bool(name) and name.lower() in INTERNAL_CLONE_TABLES


def _has_portal_id_column(layer: QgsVectorLayer) -> bool:
    try:
        return bool(layer.fields().indexOf(PORTAL_ID_PROPERTY) >= 0)
    except Exception:
        return False


#: Tables the plugin writes into a clone beside the data. Never synced.
INTERNAL_CLONE_TABLES = frozenset({CLONE_SOURCE_TABLE, BASELINE_TABLE})

#: Fewest deletes that count as "most of the layer" when they are also
#: at least half of what the clone started with.
MASS_DELETE_MIN = 3

#: A plan this large asks first however big the layer is.
MASS_DELETE_ALWAYS_ASK = 25

#: Share of the layer (as 1 in N) that asks once there are at least
#: MASS_DELETE_MIN deletes: 1 in 10, so a big layer cannot lose a tenth
#: with no prompt.
MASS_DELETE_SHARE_DIVISOR = 10


def merge_partial_baseline(
    baseline: Mapping[str, BaselineEntry],
    local: list[LocalFeature],
    stamps: Mapping[str, str | None],
    succeeded: list[SyncOp],
) -> dict[str, BaselineEntry]:
    """The baseline after only some ops landed.

    Succeeded deletes leave the baseline; succeeded creates and updates
    take their current local hashes and the portal's fresh stamp.
    Everything else is carried over untouched.
    """
    out = dict(baseline)
    wanted = {op.portal_id for op in succeeded if op.kind != "delete" and op.portal_id}
    for op in succeeded:
        if op.kind == "delete" and op.portal_id:
            out.pop(op.portal_id, None)
    if wanted:
        fresh = baseline_from_features(
            [f for f in local if f.global_id in wanted], dict(stamps)
        )
        out.update(fresh)
    return out


def stamps_for_sent(
    succeeded: list[SyncOp],
    written_stamps: Mapping[str, str | None],
    downloaded: Mapping[str, str | None],
) -> dict[str, str | None]:
    """The portal's last-edited stamp to record for each feature that was sent.

    An update takes the stamp its own reply carried; None when the reply
    had none, which later reads as "nothing to compare against" rather
    than as a conflict. A create takes the stamp from a download made
    after the send: the portal had never seen that id, so nobody else can
    have edited it in between. A download is never used for an update,
    because a peer's edit that landed between our write and the download
    would be recorded as already known.
    """
    out: dict[str, str | None] = {}
    for op in succeeded:
        if op.kind == "delete" or not op.portal_id:
            continue
        if op.kind == "create":
            out[op.portal_id] = downloaded.get(op.portal_id)
        else:
            out[op.portal_id] = written_stamps.get(op.portal_id)
    return out


def baseline_after_sync(
    baseline: Mapping[str, BaselineEntry],
    local: list[LocalFeature],
    succeeded: list[SyncOp],
    written_stamps: Mapping[str, str | None],
    downloaded: Mapping[str, str | None],
    *,
    record_untracked: bool = True,
) -> dict[str, BaselineEntry]:
    """The baseline once the sent changes have landed.

    Sent features take their local hashes (the planned content, since the
    dialog is modal) and the stamps from ``stamps_for_sent``; deleted ones
    leave. Every other feature keeps its stored entry untouched, so a peer
    edit made during the sync still shows as a conflict next time.

    A feature with an id that the baseline never held and that was not
    sent is recorded from the local file and the download, as the
    whole-file refresh always did, so it does not read as new on the next
    sync. A partly failed sync passes ``record_untracked=False``: there,
    anything not sent stays pending.
    """
    out = merge_partial_baseline(
        baseline, local, stamps_for_sent(succeeded, written_stamps, downloaded), succeeded
    )
    if record_untracked:
        for feature in local:
            if feature.global_id and feature.global_id not in out:
                out[feature.global_id] = BaselineEntry(
                    attr_hash=feature.attr_hash,
                    geom_hash=feature.geom_hash,
                    portal_edited_at=downloaded.get(feature.global_id),
                )
    return out


def mass_delete_warning(ops: list[SyncOp], baseline_size: int) -> str | None:
    """Words for the confirmation shown before a sync deletes a lot.

    A delete here is removed on the portal for everyone, so it asks when
    a plan removes 3 or more features and that is a tenth of the layer
    or more (or 25 or more whatever the size), and when it deletes and
    creates a similar number of features, which is a replace that loses
    ids, photos and related records. Returns None for a normal plan.
    """
    deletes = sum(1 for op in ops if op.kind == "delete")
    creates = sum(1 for op in ops if op.kind == "create")
    share = (
        baseline_size > 0 and deletes * MASS_DELETE_SHARE_DIVISOR >= baseline_size
    )
    bulk = deletes >= MASS_DELETE_MIN and (share or deletes >= MASS_DELETE_ALWAYS_ASK)
    replace = (
        deletes >= MASS_DELETE_MIN
        and creates >= MASS_DELETE_MIN
        and min(deletes, creates) * 2 >= max(deletes, creates)
    )
    if not (bulk or replace):
        return None
    of = f" of the {baseline_size} features this layer started with" if baseline_size > 0 else ""
    extra = (
        f" and add {creates} new ones, which replaces them (their ids, photos "
        "and related records are lost)"
        if replace
        else ""
    )
    return (
        f"This sync would delete {deletes}{of}{extra}, "
        "for everyone who uses the portal layer.\n\n"
        "If you did not do that, the layer may have been opened without its "
        "data, or a filter is hiding features. Only continue if you meant it."
    )


def _gpkg_path_from_source(source: str) -> str | None:
    """Pull the file path out of an OGR GeoPackage layer source.

    QGIS spells these ``<path>.gpkg|layername=<name>`` (the suffix is
    absent for single-layer files). Keyed on the extension rather
    than the provider name so it holds however the layer was added.
    """
    if not source:
        return None
    path = source.split("|", 1)[0].strip()
    return path if path.lower().endswith(".gpkg") else None


# -----------------------------------------------------------
# Working out what changed
# -----------------------------------------------------------


def _collect_changes(layer: QgsVectorLayer) -> tuple[list[EditedFeature], str]:
    """Find a layer's pending changes, by whichever route suits it.

    Returns the changes and, if the layer cannot be read right now, a
    sentence explaining why instead.

    Two routes, and the split is forced by what each kind of layer
    actually is:

      - An offline clone is a GeoPackage the plugin wrote, so it
        carries a baseline of how every feature looked when it was
        cloned. Comparing the file against that baseline is what makes
        the changes DURABLE: they survive saving, closing QGIS, and
        reopening next week, because they live in the file rather than
        in a UI buffer.
      - A live OAPIF layer has no local file, so there is nothing to
        baseline against and QGIS's pending edit buffer is the only
        record that exists. That path keeps its original behaviour and
        its original limitation.

    The clone route deliberately reads only SAVED state. That is the
    fix for the flaw the buffer version had: it could push edits that
    were still unsaved, after which answering "discard" in QGIS left
    the portal holding changes the local file never had, with nothing
    aware the two had diverged.
    """
    gpkg_path = _gpkg_path_from_source(layer.source())
    if gpkg_path is None or read_clone_source(gpkg_path) is None:
        return _collect_edits(layer), ""

    if not has_baseline(gpkg_path):
        return [], (
            "This copy was made by an older version of the plugin, which "
            "did not record what it started from. Clone the layer again "
            "to sync it."
        )
    if _layer_has_unsaved_edits(layer):
        return [], (
            "This layer has unsaved edits. Save them first (the pencil, "
            "then Save Layer Edits), then reopen this window. Only saved "
            "work is sent, so that discarding edits afterwards can never "
            "leave the portal out of step with your copy."
        )
    baseline = read_baseline(gpkg_path)
    return plan_local_changes(read_local_features(layer), baseline), ""


def _layer_has_unsaved_edits(layer: QgsVectorLayer) -> bool:
    try:
        return bool(layer.isModified())
    except AttributeError:
        return False


# -----------------------------------------------------------
# QGIS edit-buffer extraction
# -----------------------------------------------------------


def _collect_edits(layer: QgsVectorLayer) -> list[EditedFeature]:
    """Walk a layer's edit buffer and produce EditedFeature records.

    We deliberately don't import qgis from the planner module; this
    helper bridges the two. Returns an empty list if the layer
    isn't in edit mode (the dialog still shows a 0-op plan).
    """
    buf = layer.editBuffer()
    if buf is None:
        return []

    out: list[EditedFeature] = []

    # 1) Added features. fid is negative for unsaved adds. A feature
    # that was added locally AND already pushed once carries the
    # portal id the last push wrote back into its portal-id column;
    # send those as updates so pushing twice before a commit cannot
    # duplicate them server-side.
    for fid, feat in buf.addedFeatures().items():
        existing_id = _portal_id_from_feature(feat)
        out.append(
            EditedFeature(
                kind="create" if existing_id is None else "update",
                portal_id=existing_id,
                qgis_fid=int(fid),
                geometry=_geom_to_geojson(feat),
                properties=_props_to_dict(feat),
            )
        )

    # 2) Changed geometries.
    for fid, geom in buf.changedGeometries().items():
        feat = _lookup_feature(layer, int(fid))
        out.append(
            EditedFeature(
                kind="update",
                portal_id=_portal_id_from_feature(feat),
                qgis_fid=int(fid),
                geometry=_geom_to_geojson_from_geom(geom),
                properties=None,
            )
        )

    # 3) Changed attribute values. The buffer stores per-fid dicts
    # keyed by attribute index; we resolve them to field names.
    field_names = [f.name() for f in layer.fields()]
    for fid, attr_map in buf.changedAttributeValues().items():
        feat = _lookup_feature(layer, int(fid))
        props: dict = {}
        for idx, value in attr_map.items():
            try:
                name = field_names[int(idx)]
            except (IndexError, ValueError):
                continue
            props[name] = _coerce_attr_value(value)
        out.append(
            EditedFeature(
                kind="update",
                portal_id=_portal_id_from_feature(feat),
                qgis_fid=int(fid),
                geometry=None,
                properties=props,
            )
        )

    # 4) Deletions.
    for fid in buf.deletedFeatureIds():
        feat = _lookup_feature(layer, int(fid))
        out.append(
            EditedFeature(
                kind="delete",
                portal_id=_portal_id_from_feature(feat),
                qgis_fid=int(fid),
            )
        )

    return out


def _lookup_feature(layer: QgsVectorLayer, fid: int) -> QgsFeature | None:
    request = layer.getFeature(fid)
    if request is None or not request.isValid():
        return None
    return request


def _portal_id_from_feature(feat: QgsFeature | None) -> str | None:
    if feat is None:
        return None
    for name in _PORTAL_ID_FIELDS:
        try:
            value = feat[name]
        except (KeyError, IndexError):
            continue
        if value is None:
            continue
        return str(value)
    return None


def _geom_to_geojson(feat: QgsFeature) -> dict | None:
    if feat is None or not feat.hasGeometry():
        return None
    geom = feat.geometry()
    if geom.isEmpty():
        return None
    return _geom_to_geojson_from_geom(geom)


def _geom_to_geojson_from_geom(geom) -> dict | None:
    # QgsGeometry.asJson() serializes just the geometry, which is
    # exactly the GeoJSON fragment the portal's feature CRUD takes.
    import json

    raw = geom.asJson()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _props_to_dict(feat: QgsFeature) -> dict:
    out: dict = {}
    if feat is None:
        return out
    fields = feat.fields()
    for i in range(fields.count()):
        name = fields[i].name()
        if name == PORTAL_ID_PROPERTY:
            # Local bookkeeping column (which feature this row IS on
            # the portal), not layer data; pushing it would smuggle a
            # plugin-internal property into the portal's row.
            continue
        out[name] = _coerce_attr_value(feat.attribute(i))
    return out


def _coerce_attr_value(value):
    # QVariant types come back as native Python in PyQt5/6 most of
    # the time, but NULL and Date objects need a normalization pass.
    if value is None:
        return None
    # Dates and times go out as ISO 8601; sent as-is, a QDateTime was
    # serialised as its repr and the portal rejected the write.
    is_temporal, text = temporal_iso(value)
    if is_temporal:
        return text
    # QVariant NULL stringifies as 'NULL' but the safer check is
    # the absence of a meaningful __bool__ on the typed value.
    s = str(value)
    if s == "NULL":
        return None
    return value


# -----------------------------------------------------------
# Worker-side op execution (one HTTP call per op; the task loop
# above sequences them).
# -----------------------------------------------------------


@dataclass(frozen=True)
class _PushOutcome:
    """What the push task hands back to the GUI callback."""

    failures: list[tuple[SyncOp, str]]
    attempted: int
    cancelled: bool
    created_ids: list[tuple[int, str]] = field(default_factory=list)
    """(qgis fid, portal feature id) for every successfully pushed
    create, so the GUI callback can write the ids back into the
    layer's portal-id column."""
    succeeded: list[SyncOp] = field(default_factory=list)
    """Every op the portal accepted, so a partly failed sync can move the
    baseline for exactly those and leave the rest pending."""
    written_stamps: dict[str, str | None] = field(default_factory=dict)
    """The last-edited stamp each accepted update's own reply carried,
    keyed by feature id (None when the reply had none). The baseline takes
    its stamps for sent features from here, not from a download made after
    the writes, so a peer's edit that landed in between is not recorded as
    already known."""


def _feature_is_gone(exc: NotFoundError) -> bool:
    """True only when the portal says the feature itself is not found."""
    from gratisgis_client.http import extract_message

    message = extract_message(getattr(exc, "body", None)) or str(exc)
    return message.strip().rstrip(".").lower() == "feature not found"


#: Shown when the portal refuses a write because the feature changed
#: after it was read for the sync.
CHANGED_WHILE_SYNCING = (
    "Changed on the portal while you were syncing, so it was not "
    "overwritten. Sync again to review it."
)


def push_ops(
    client: GratisGISClient,
    ops: list[SyncOp],
    *,
    item_id: str,
    layer_id: str,
    base_heads: dict[str, str],
    is_canceled: Callable[[], bool],
    set_progress: Callable[[float], None],
) -> _PushOutcome:
    """Send every op, one at a time, and report what landed and what did not.

    Runs on the background task. A failed op never stops the rest, and
    every op the portal accepts is recorded in ``succeeded`` so a partly
    failed sync can move the baseline for exactly those.
    """
    failures: list[tuple[SyncOp, str]] = []
    created_ids: list[tuple[int, str]] = []
    succeeded: list[SyncOp] = []
    written_stamps: dict[str, str | None] = {}
    attempted = 0
    for i, op in enumerate(ops, start=1):
        if is_canceled():
            # Return normally so the summary can report how
            # far the push got; ops already sent stay sent.
            return _PushOutcome(
                failures,
                attempted,
                cancelled=True,
                created_ids=created_ids,
                succeeded=succeeded,
                written_stamps=written_stamps,
            )
        try:
            new_id = _apply_op(
                client,
                item_id=item_id,
                layer_id=layer_id,
                op=op,
                base_heads=base_heads,
                written_stamps=written_stamps,
            )
        except ConflictError:
            _log.warning("op hit a newer portal edit: %s", op)
            failures.append((op, CHANGED_WHILE_SYNCING))
        except Exception as e:  # pragma: no cover - defensive
            _log.exception("op failed: %s", op)
            failures.append((op, format_error(e)))
        else:
            succeeded.append(op)
            if op.kind == "create" and new_id is not None and op.qgis_fid is not None:
                created_ids.append((op.qgis_fid, new_id))
        attempted = i
        set_progress(i * 100.0 / len(ops))
    return _PushOutcome(
        failures,
        attempted,
        cancelled=False,
        created_ids=created_ids,
        succeeded=succeeded,
        written_stamps=written_stamps,
    )


def _apply_op(
    client: GratisGISClient,
    *,
    item_id: str,
    layer_id: str,
    op: SyncOp,
    base_heads: dict[str, str] | None = None,
    written_stamps: dict[str, str | None] | None = None,
) -> str | None:
    """Execute one op against the portal.

    Returns the portal-assigned feature id for creates (the append
    response's ``globalIds`` is order-aligned with the request, and
    each create sends exactly one feature), ``None`` for everything
    else.
    """
    if op.kind == "create":
        result = client.features.append(
            item_id=item_id,
            layer_id=layer_id,
            features=[
                # The id travels with the create when the caller has
                # one. A clone mints it and records it locally BEFORE
                # sending, which is what makes a retry safe: the portal
                # dedupes an append on globalId, so resending after a
                # lost response cannot produce a second copy. Sending
                # None leaves the portal to assign one, which is still
                # right for the live-OAPIF path where there is no local
                # file to have recorded anything in.
                FeatureIn(
                    global_id=op.portal_id,
                    geometry=op.geometry,
                    properties=op.properties,
                )
            ],
        )
        if result.global_ids:
            return result.global_ids[0]
        return op.portal_id
    if op.kind == "update":
        if op.portal_id is None:
            # The planner never emits an update without one; failing
            # loudly beats PATCHing an empty id and misreporting sync.
            raise ValueError("update op without a portal id")
        result = client.features.update(
            item_id=item_id,
            layer_id=layer_id,
            feature_id=op.portal_id,
            geometry=op.geometry,
            properties=op.properties,
            base_observation_id=(base_heads or {}).get(op.portal_id),
        )
        if written_stamps is not None:
            stamp = getattr(result, "edited_at", None)
            written_stamps[op.portal_id] = stamp
            if stamp is None:
                _log.warning(
                    "the portal's reply for %s carried no edit stamp, so conflict "
                    "checks are off for it until it is downloaded again",
                    op.portal_id,
                )
        return None
    if op.kind == "delete":
        if op.portal_id is None:
            raise ValueError("delete op without a portal id")
        try:
            client.features.delete(
                item_id=item_id,
                layer_id=layer_id,
                feature_id=op.portal_id,
                base_observation_id=(base_heads or {}).get(op.portal_id),
            )
        except NotFoundError as exc:
            # A feature that is already gone is the state a delete asks
            # for (the reply to an earlier delete was lost, QGIS stopped
            # after sending it, or someone else deleted it). Counting it
            # as a failure left the id in the baseline and failed every
            # later sync. Only the portal's "feature not found" counts: a
            # missing layer or item, or anything else, stays a failure.
            if not _feature_is_gone(exc):
                raise
            _log.info("delete of %s: already gone on the portal", op.portal_id)
        return None
    raise AssertionError(f"unknown op kind: {op.kind!r}")


def _stamp_minted_ids(
    layer: QgsVectorLayer | None, ops: list[SyncOp]
) -> bool:
    """Write each create's minted id into the clone before sending.

    Returns False if the write could not be made, in which case the
    caller must not send: an unrecorded id turns a retry into a
    duplicate, which is the one failure mode the whole minting scheme
    exists to prevent.

    A no-op when there is nothing to stamp, or when every create
    already carries its id from a previous attempt, which is the
    normal state on a retry.
    """
    pending = [
        op
        for op in ops
        if op.kind == "create" and op.portal_id and op.qgis_fid is not None
    ]
    if not pending:
        return True
    if layer is None:
        return False
    try:
        index = layer.fields().indexOf(PORTAL_ID_PROPERTY)
        if index < 0:
            # A clone always has this column; its absence means this is
            # not the file we think it is, so refuse rather than invent
            # a column on someone's layer.
            _log.warning("clone layer has no %r column", PORTAL_ID_PROPERTY)
            return False
        if not layer.startEditing():
            return False
        for op in pending:
            layer.changeAttributeValue(op.qgis_fid, index, op.portal_id)
        if not layer.commitChanges():
            _log.warning("could not commit minted ids: %s", layer.commitErrors())
            layer.rollBack()
            return False
    except Exception:
        _log.exception("could not stamp minted ids")
        return False
    return True


def _write_portal_ids(layer: QgsVectorLayer, ids: dict[int, str]) -> bool:
    """Write portal ids into the clone's id column, all or nothing.

    Used to put blanked ids back. Returns False, with nothing changed and
    the layer out of edit mode, if the column is missing, any one id cannot
    be set, an error is raised partway, or the write cannot be committed.
    """
    editing = False
    try:
        index = layer.fields().indexOf(PORTAL_ID_PROPERTY)
        if index < 0:
            _log.warning("clone layer has no %r column", PORTAL_ID_PROPERTY)
            return False
        if not layer.startEditing():
            return False
        editing = True
        for fid, portal_id in ids.items():
            if not layer.changeAttributeValue(fid, index, portal_id):
                _log.warning("could not set the portal id on feature %s", fid)
                layer.rollBack()
                return False
        if not layer.commitChanges():
            _log.warning("could not commit restored ids: %s", layer.commitErrors())
            layer.rollBack()
            return False
    except Exception:
        _log.exception("could not restore portal ids")
        if editing:
            try:
                layer.rollBack()
            except Exception:
                _log.exception("could not roll back the restored ids")
        return False
    return True


def _write_back_created_ids(
    layer: QgsVectorLayer | None, created: list[tuple[int, str]]
) -> None:
    """Stamp portal-assigned ids onto pushed creates, best-effort.

    Without this, the pushed features stay id-less in the local edit
    buffer and a second Push (or the offline-sync retry path) sends
    them as fresh creates, duplicating rows server-side. The write
    targets the clone flow's canonical portal-id column; layers
    without that column (the common live-OAPIF case, whose schema is
    the portal layer's own fields) just log, because inventing a
    column on someone's layer is worse than an informed no-op.
    Runs on the GUI thread, the only place a live layer may be
    touched.
    """
    if not created:
        return
    if layer is None:
        _log.info("created-id write-back skipped: layer no longer available")
        return
    try:
        idx = layer.fields().indexOf(PORTAL_ID_PROPERTY)
    except Exception:  # pragma: no cover - defensive
        _log.exception("created-id write-back: fields() lookup failed")
        return
    if idx < 0:
        _log.info(
            "Layer has no %r column; %d created feature id(s) were not "
            "written back (pushing again before committing would "
            "re-create them)",
            PORTAL_ID_PROPERTY,
            len(created),
        )
        return
    for fid, portal_id in created:
        try:
            ok = bool(layer.changeAttributeValue(fid, idx, portal_id))
        except Exception:  # pragma: no cover - defensive
            _log.exception("created-id write-back failed for qgis fid %s", fid)
            continue
        if not ok:
            _log.warning("created-id write-back rejected for qgis fid %s", fid)
