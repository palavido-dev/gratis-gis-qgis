# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update a map that is already on the portal from the QGIS project.

Opened from the Publish map dialog. Choosing a map reads it and shows
what the update would do, before anything is written. Layers already on
the portal map keep everything set on the portal (styling, pop-ups,
field marks); the project only adds layers. Nothing is taken out unless
ticked. The write carries the time the map was read, so a newer edit on
the portal is never overwritten. Words follow the ArcGIS Pro add-in.
"""
from __future__ import annotations

from typing import Any

from qgis.PyQt.QtCore import Qt  # type: ignore[import-not-found]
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
    MapMerge,
    UpdateReading,
    UpdateRefused,
    merge_map,
    preview_lines,
    preview_warning,
    read_for_update,
    removal_candidates,
    write_update,
)
from ..tasks import format_error, run_in_task

_log = get_logger(__name__)

_MUTED = "color: gray;"
_WARNING = (
    "background-color: rgba(245, 166, 35, 45); border-radius: 4px; padding: 6px 8px;"
)


def _plain(text: str = "", style: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        label.setStyleSheet(style)
    return label


class UpdateMapDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        profile: Any,
        project_data: dict[str, Any],
        fixed_map: tuple[str, str] | None = None,
        left_out: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Update map")
        self.setMinimumWidth(460)
        self._profile = profile
        self._project_data = project_data
        self._closed = False
        self._maps: list[Any] = []
        self._reading: UpdateReading | None = None
        self._merge: MapMerge | None = None
        self._look = 0  # bumped per preview so a late answer is ignored

        self._combo = QComboBox()
        self._fixed = fixed_map
        if fixed_map is None:
            self._combo.addItem("(loading your maps...)", None)
        else:
            # Started from a map's own menu: no list to pick from.
            self._combo.addItem(fixed_map[1], fixed_map[0])
            self._combo.setEnabled(False)
        self._take_out = QCheckBox("Also take out layers that are no longer in this project")
        self._take_out.setVisible(False)

        self._heading = _plain("", "font-size: 14pt; font-weight: bold;")
        self._lines = _plain()
        self._warning = _plain("", _WARNING)
        self._warning.setVisible(False)
        self._status = _plain("", _MUTED)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Update map")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        buttons.accepted.connect(self._on_update)
        buttons.rejected.connect(self.reject)
        self._buttons = buttons

        layout = QVBoxLayout(self)
        if fixed_map is None:
            layout.addWidget(_plain("Map to update (the maps you own)", _MUTED))
            layout.addWidget(self._combo)
        layout.addWidget(self._heading)
        layout.addWidget(self._lines)
        layout.addWidget(self._take_out)
        layout.addWidget(self._warning)
        layout.addWidget(self._status)
        if left_out:
            layout.addWidget(
                _plain(
                    f"Not on the portal, so left out: {', '.join(left_out[:5])}"
                    + (" and more" if len(left_out) > 5 else ""),
                    _MUTED,
                )
            )
        layout.addStretch(1)
        layout.addWidget(buttons)
        self._combo.currentIndexChanged.connect(lambda _i: self._preview())
        self._take_out.toggled.connect(lambda _on: self._show_merge())
        if fixed_map is None:
            self._load_maps()
        else:
            self._preview()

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
            self._combo.blockSignals(True)
            self._combo.clear()
            if not self._maps:
                self._combo.addItem("(you have no maps on this portal)", None)
            for item in self._maps:
                self._combo.addItem(item.title, item.id)
            self._combo.blockSignals(False)
            self._preview()

        def failed(exc: BaseException) -> None:
            if self._closed:
                return
            self._combo.clear()
            self._combo.addItem("(could not load your maps)", None)
            self._status.setText(format_error(exc))

        run_in_task("GratisGIS: list maps", fetch, done, failed, cancelable=False)

    # ----- What an update would do -----

    def _busy(self, busy: bool) -> None:
        self._combo.setEnabled(not busy and self._fixed is None)
        self._take_out.setEnabled(not busy)
        if busy:
            self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

    def _preview(self) -> None:
        """Read the chosen map and show what the update would do."""
        self._reading = None
        self._merge = None
        self._heading.setText("")
        self._lines.setText("")
        self._warning.setVisible(False)
        self._take_out.setVisible(False)
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        map_id = self._combo.currentData()
        if not map_id:
            return
        self._look += 1
        look = self._look
        self._status.setText("Reading the map on the portal...")

        def read(_h: object) -> UpdateReading:
            return read_for_update(get_client(self._profile), map_id)

        def done(reading: UpdateReading) -> None:
            if self._closed or look != self._look:
                return
            self._status.setText("")
            self._reading = reading
            self._show_merge()

        def refused(exc: BaseException) -> None:
            if self._closed or look != self._look:
                return
            self._status.setText(str(exc) if isinstance(exc, UpdateRefused) else format_error(exc))

        run_in_task("GratisGIS: read map", read, done, refused, cancelable=False)

    def _show_merge(self) -> None:
        reading = self._reading
        if reading is None:
            return
        try:
            merged = merge_map(
                reading.data, self._project_data, remove_missing=self._take_out.isChecked()
            )
        except ValueError as exc:
            self._status.setText(str(exc))
            return
        self._merge = merged
        self._heading.setText(reading.title)
        self._lines.setText("\n".join(preview_lines(merged)))
        # Offered only when something on the map is not in the project.
        gone = removal_candidates(reading.data, self._project_data)
        self._take_out.setVisible(bool(gone) or self._take_out.isChecked())
        warning = preview_warning(reading.collection_count, bool(merged.added))
        self._warning.setText(warning)
        self._warning.setVisible(bool(warning))
        changes = bool(merged.added or merged.removed)
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(changes)

    # ----- The update -----

    def _on_update(self) -> None:
        map_id = self._combo.currentData()
        reading, merged = self._reading, self._merge
        if not map_id or reading is None or merged is None:
            return
        if merged.marks_lost:
            answer = QMessageBox.question(
                self,
                "Field marks",
                "These have a field mark, so crews lose them if they are taken out: "
                + ", ".join(merged.marks_lost) + ".\n\nTake them out?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._status.setText("Nothing was changed.")
                return
        self._busy(True)
        self._status.setText("Writing the map...")

        def write(_h: object) -> None:
            write_update(get_client(self._profile), map_id, merged.data, reading.updated_at)

        def done(_r: object) -> None:
            if self._closed:
                return
            _tell_updated(self, reading.title)
            self.accept()

        def failed(exc: BaseException) -> None:
            _log.error("map update failed", exc_info=exc)
            if self._closed:
                return
            self._busy(False)
            self._status.setText("")
            text = str(exc) if isinstance(exc, UpdateRefused) else format_error(exc)
            QMessageBox.warning(self, "Not updated", text)
            self._preview()

        run_in_task("GratisGIS: update map", write, done, failed, cancelable=False)


def _tell_updated(parent: Any, title: str) -> None:
    """A notice in the QGIS message bar: nothing was left undone here."""
    from qgis.utils import iface  # type: ignore[import-not-found]

    text = f'"{title}" was updated.'
    if iface is not None:
        iface.messageBar().pushSuccess("Map ready", text)
    else:
        QMessageBox.information(parent, "Map ready", text)
