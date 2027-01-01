# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update a map that is already on the portal from the QGIS project.

Opened from the Publish map dialog. Layers already on the portal map
keep everything set on the portal (styling, pop-ups, field marks); the
project only adds layers. Nothing is taken out unless ticked. Before
anything is written the portal is asked which data collections follow
the map, and the write carries the time it was read so a newer edit on
the portal is never overwritten. Words follow the ArcGIS Pro add-in.
"""
from __future__ import annotations

from typing import Any

from qgis.PyQt.QtWidgets import (  # type: ignore[import-not-found]
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from ..log import get_logger
from ..portal import get_client, list_items
from ..publish.map_update import (
    UpdateRefused,
    collections_question,
    merge_map,
    read_for_update,
    removal_candidates,
    write_update,
)
from ..tasks import format_error, run_in_task

_log = get_logger(__name__)


class UpdateMapDialog(QDialog):
    def __init__(
        self, parent: QWidget | None, profile: Any, project_data: dict[str, Any]
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Update a map on the portal")
        self.setMinimumWidth(460)
        self._profile = profile
        self._project_data = project_data
        self._closed = False
        self._maps: list[Any] = []

        self._combo = QComboBox()
        self._combo.addItem("(loading your maps...)", None)
        self._take_out = QCheckBox(
            "Take out layers that are no longer in this project "
            "(otherwise they stay on the map)"
        )
        note = QLabel(
            "Layers already on the map keep their styling, pop-ups and field "
            "marks. Layers new to the map are added at the top without a field mark."
        )
        note.setWordWrap(True)
        self._status = QLabel("")
        self._status.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Update map")
        buttons.accepted.connect(self._on_update)
        buttons.rejected.connect(self.reject)
        self._buttons = buttons

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Map to update (the maps you own):"))
        layout.addWidget(self._combo)
        layout.addWidget(self._take_out)
        layout.addWidget(note)
        layout.addWidget(self._status)
        layout.addWidget(buttons)
        self._load_maps()

    def done(self, result: int) -> None:  # QGIS API name
        self._closed = True
        super().done(result)

    # ----- Loading the list -----

    def _load_maps(self) -> None:
        owner = self._profile.user_id or None

        def fetch(_h: object) -> list[Any]:
            return list(list_items(self._profile, types=["map"], owner_id=owner))

        def done(items: list[Any]) -> None:
            if self._closed:
                return
            self._maps = sorted(items, key=lambda i: i.title.lower())
            self._combo.clear()
            if not self._maps:
                self._combo.addItem("(you have no maps on this portal)", None)
                return
            for item in self._maps:
                self._combo.addItem(item.title, item.id)

        def failed(exc: BaseException) -> None:
            if self._closed:
                return
            self._combo.clear()
            self._combo.addItem("(could not load your maps)", None)
            self._status.setText(format_error(exc))

        run_in_task("GratisGIS: list maps", fetch, done, failed, cancelable=False)

    # ----- The update -----

    def _busy(self, busy: bool) -> None:
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not busy)
        self._combo.setEnabled(not busy)

    def _on_update(self) -> None:
        map_id = self._combo.currentData()
        if not map_id:
            QMessageBox.information(self, "Update map", "Pick the map to update.")
            return
        self._busy(True)
        self._status.setText("Reading the map on the portal...")

        def read(_h: object) -> Any:
            return read_for_update(get_client(self._profile), map_id)

        def refused(exc: BaseException) -> None:
            if self._closed:
                return
            self._busy(False)
            self._status.setText("")
            text = str(exc) if isinstance(exc, UpdateRefused) else format_error(exc)
            QMessageBox.warning(self, "Not updated", text)

        run_in_task("GratisGIS: read map", read, lambda r: self._confirm(map_id, r), refused, cancelable=False)

    def _confirm(self, map_id: str, reading: Any) -> None:
        if self._closed:
            return
        remove = self._take_out.isChecked()
        if reading.collection_count > 0:
            answer = QMessageBox.question(
                self,
                "Data collections follow this map",
                collections_question(reading.collection_count, reading.collection_titles),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._busy(False)
                self._status.setText("Nothing was changed.")
                return
        if remove:
            gone = removal_candidates(reading.data, self._project_data)
            marked = [
                str(e.get("title") or e.get("id"))
                for e in gone
                if isinstance(e.get("interactions"), dict)
                and e["interactions"].get("editingEnabled") is True
            ]
            if marked:
                answer = QMessageBox.question(
                    self,
                    "Field marks",
                    "These have a field mark, so crews lose them if they are taken out: "
                    + ", ".join(marked) + ".\n\nTake them out?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self._busy(False)
                    self._status.setText("Nothing was changed.")
                    return
        try:
            merged = merge_map(reading.data, self._project_data, remove_missing=remove)
        except ValueError as exc:
            self._busy(False)
            QMessageBox.warning(self, "Not updated", str(exc))
            return
        self._status.setText("Writing the map...")

        def write(_h: object) -> None:
            write_update(get_client(self._profile), map_id, merged.data, reading.updated_at)

        def done(_r: object) -> None:
            if self._closed:
                return
            QMessageBox.information(
                self,
                "Map updated",
                f"Updated '{reading.title}'.\n\n" + "\n".join(merged.report()),
            )
            self.accept()

        def failed(exc: BaseException) -> None:
            _log.error("map update failed", exc_info=exc)
            if self._closed:
                return
            self._busy(False)
            self._status.setText("")
            text = str(exc) if isinstance(exc, UpdateRefused) else format_error(exc)
            QMessageBox.warning(self, "Not updated", text)

        run_in_task("GratisGIS: update map", write, done, failed, cancelable=False)
