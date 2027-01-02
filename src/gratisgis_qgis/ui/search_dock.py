# SPDX-License-Identifier: AGPL-3.0-or-later
"""Search dock widget (Phase 2).

The Browser tree (Phase 1) is great for "I know what folder it's
in" navigation. The Search dock is for "find me everything tagged
parcels in the org's Maps." Two filters in v1:

  - free-text query against title + description + tags (`?q=`)
  - item-type filter (data_layer, map, web_app, ...)

Results render as a list with double-click = "add to QGIS canvas"
(routes through the same OAPIF URI shape Phase 1 emits) and
right-click = "show item properties" (opens the ItemPropertiesDialog
from Phase 2's other widget).

The dock keeps a single live connection profile pick at the top so
multi-portal users can swap between portals without re-typing the
query. The picker reads the same ConnectionStore the Browser tree
uses, so adding/removing a profile updates both surfaces.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qgis.PyQt.QtCore import Qt  # type: ignore[import-not-found]
from qgis.PyQt.QtWidgets import (  # type: ignore[import-not-found]
    QCheckBox,
    QComboBox,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gratisgis_client.models.item import ItemSummary, ItemType

from ..browser.buckets import ACCESS_LABELS, is_qgis_consumable
from ..layer_targets import LayerTarget, resolve_layer_target
from ..log import get_logger
from ..portal import list_items
from ..settings import ConnectionStore
from ..tasks import format_error, run_in_task

if TYPE_CHECKING:
    from qgis.gui import QgisInterface  # type: ignore[import-not-found]

_log = get_logger(__name__)

SEARCH_LIMIT = 500
"""Search shows this many rows at most; the rest need a narrower search."""


# The user-facing type filter. None means "any (QGIS-consumable)
# type". Restricted to types we actually display -- the search
# dock filters out non-consumable items from results anyway (see
# is_qgis_consumable below), so offering a filter that returns 0
# results would be a footgun.
_TYPE_FILTERS: list[tuple[str, ItemType | None]] = [
    ("Any type", None),
    ("Map", "map"),
    ("Data layer", "data_layer"),
    ("Derived layer", "derived_layer"),
    ("Tile layer", "tile_layer"),
    ("Basemap", "basemap"),
    ("Connected service", "service"),
    ("ArcGIS service", "arcgis_service"),
    ("WMS service", "wms_service"),
    ("WFS service", "wfs_service"),
]


class GratisGISSearchDock(QDockWidget):
    """Right-side dock with a search bar + results list."""

    OBJECT_NAME = "gratisgis_search_dock"

    def __init__(self, iface: QgisInterface, parent: QWidget | None = None) -> None:
        super().__init__("GratisGIS search", parent)
        self.setObjectName(self.OBJECT_NAME)
        self._iface = iface
        self._store = ConnectionStore()
        # Monotonic search id; results for anything but the newest
        # search are dropped so a slow earlier query cannot overwrite
        # a faster later one.
        self._search_seq = 0

        # ----- Toolbar row -----
        self._connection_combo = QComboBox()
        self._reload_connections()

        self._type_combo = QComboBox()
        for label, _ in _TYPE_FILTERS:
            self._type_combo.addItem(label)

        self._query_input = QLineEdit()
        self._query_input.setPlaceholderText("Search by title, description, or tag")
        self._query_input.returnPressed.connect(self._on_search)

        self._only_mine = QCheckBox("Only mine")
        self._only_mine.setToolTip("Show only the items you own.")

        self._search_btn = QPushButton("Search")
        self._search_btn.clicked.connect(self._on_search)

        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Portal:"))
        top_row.addWidget(self._connection_combo, 2)
        top_row.addWidget(QLabel("Type:"))
        top_row.addWidget(self._type_combo, 1)

        mid_row = QHBoxLayout()
        mid_row.addWidget(self._query_input, 5)
        mid_row.addWidget(self._only_mine)
        mid_row.addWidget(self._search_btn)

        # ----- Results list -----
        self._results = QListWidget()
        self._results.itemDoubleClicked.connect(self._on_double_click)
        self._results.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._results.customContextMenuRequested.connect(
            self._on_results_context_menu
        )

        self._status = QLabel("")
        self._status.setStyleSheet("color: #888;")

        layout = QVBoxLayout()
        layout.addLayout(top_row)
        layout.addLayout(mid_row)
        layout.addWidget(self._results, 1)
        layout.addWidget(self._status)

        container = QWidget()
        container.setLayout(layout)
        self.setWidget(container)

    # ----- Public surface -----

    def refresh_connections(self) -> None:
        """Re-read the connection store and rebuild the picker.

        Called by the plugin shell when the connection manager
        dialog closes so a freshly added profile shows up here
        without restarting the plugin.
        """
        self._reload_connections()
        # Whatever was listed came from a sign-in that may be gone now.
        self._search_seq += 1
        self._results.clear()
        self._status.setText("")

    # ----- Internals -----

    def _reload_connections(self) -> None:
        self._connection_combo.blockSignals(True)
        self._connection_combo.clear()
        names = self._store.list_names()
        if not names:
            self._connection_combo.addItem("(no connections)", userData=None)
            self._connection_combo.setEnabled(False)
        else:
            for name in names:
                profile = self._store.get(name)
                if profile is None:
                    continue
                self._connection_combo.addItem(profile.display_label, userData=name)
            self._connection_combo.setEnabled(True)
        self._connection_combo.blockSignals(False)

    def _selected_profile_name(self) -> str | None:
        return self._connection_combo.currentData()

    def _selected_type(self) -> ItemType | None:
        idx = self._type_combo.currentIndex()
        if idx < 0 or idx >= len(_TYPE_FILTERS):
            return None
        return _TYPE_FILTERS[idx][1]

    def _on_search(self) -> None:
        profile_name = self._selected_profile_name()
        if not profile_name:
            self._status.setText("Pick a connection first.")
            return
        profile = self._store.get(profile_name)
        if profile is None or not profile.is_discovered:
            self._status.setText(
                "Selected connection isn't signed in yet. Open the connection "
                "manager to sign in."
            )
            return

        query = self._query_input.text().strip() or None
        type_filter = self._selected_type()
        owner_id: str | None = None
        if self._only_mine.isChecked():
            owner_id = profile.user_id or None
            if owner_id is None:
                self._status.setText(
                    "Sign in again to use Only mine. This sign-in does not say who you are."
                )
                return

        self._search_seq += 1
        seq = self._search_seq
        self._search_btn.setEnabled(False)
        self._status.setText("Searching...")
        self._results.clear()

        def fetch(_handle) -> list[ItemSummary]:
            return list_items(
                profile,
                types=[type_filter] if type_filter else None,
                query=query,
                owner_id=owner_id,
                limit=SEARCH_LIMIT,
            )

        def done(items: list[ItemSummary]) -> None:
            if seq != self._search_seq:
                return
            self._search_btn.setEnabled(True)
            self._render_results(items, bool(getattr(items, "truncated", False)))

        def failed(exc: BaseException) -> None:
            if seq != self._search_seq:
                return
            _log.error("Search failed", exc_info=exc)
            self._search_btn.setEnabled(True)
            self._status.setText(f"Search failed: {format_error(exc)}")

        run_in_task("GratisGIS search", fetch, done, failed, cancelable=False)

    def _render_results(self, items: list[ItemSummary], truncated: bool = False) -> None:
        # Trim to types QGIS can actually consume so the result
        # list doesn't show items (forms, dashboards, web apps,
        # themes, templates, pick lists, boundaries) the user has
        # no add-to-canvas action for. Matches the Browser tree's
        # same filter (see browser/buckets.is_qgis_consumable).
        items = [it for it in items if is_qgis_consumable(it)]
        for it in sorted(items, key=lambda i: i.title.lower()):
            row = QListWidgetItem(_format_result_row(it))
            row.setData(Qt.ItemDataRole.UserRole, it.to_api_dict())
            row.setToolTip(_format_tooltip(it))
            self._results.addItem(row)
        note = (
            f" Showing the first {SEARCH_LIMIT}; narrow the search to see others."
            if truncated
            else ""
        )
        self._status.setText(f"{len(items)} result(s).{note}")

    def _on_double_click(self, item: QListWidgetItem) -> None:
        """Add the picked item to the canvas the same way the tree does.

        This used to build its own URIs for exactly two item types,
        which drifted badly: it still pointed data layers at the
        public-only OAPIF surface (so private ones came back empty) and
        tile layers at the vector-tile surface that does not exist for
        them, and it refused basemaps outright even though the Browser
        tree adds them happily.

        Rather than duplicate that routing a second time, it now builds
        the very same Browser leaf the tree would build and adds
        whatever that leaf says it is. One implementation, so the two
        entry points cannot disagree again.
        """
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(payload, dict):
            return
        try:
            summary = ItemSummary.from_api(payload)
        except Exception:  # pragma: no cover
            return
        profile_name = self._selected_profile_name()
        if not profile_name:
            return
        profile = self._store.get(profile_name)
        if profile is None:
            return

        # A map is not one layer; double-click opens the whole stack,
        # the same flow the Browser tree runs (#23). Routed before the
        # leaf resolution below, which only knows how to add single
        # layers.
        if (summary.type or "").replace("-", "_") == "map":
            from ..open_map import launch_open_map

            launch_open_map(profile, summary.id, summary.title, self._iface)
            return

        # Resolving a leaf fetches the item envelope, so it belongs off
        # the GUI thread like every other network call in the plugin.
        def resolve(_handle) -> LayerTarget | None:
            return resolve_layer_target(profile, summary)

        def done(target: LayerTarget | None) -> None:
            self._status.setText("")
            if target is None:
                QMessageBox.information(
                    self,
                    "Open in QGIS",
                    f"'{summary.title}' cannot be added to the canvas. "
                    "Open it in the portal instead.",
                )
                return
            if target.message:
                QMessageBox.information(self, "Open in QGIS", target.message)
                return
            self._add_target(target)

        def failed(exc: BaseException) -> None:
            self._status.setText("")
            QMessageBox.warning(
                self, "Open in QGIS", f"Could not add the layer: {format_error(exc)}"
            )

        self._status.setText(f"Opening {summary.title}...")
        run_in_task(
            f"GratisGIS open {summary.title}", resolve, done, failed, cancelable=False
        )

    def _add_target(self, target: LayerTarget) -> None:
        """Hand the resolved leaf to the matching iface entry point."""
        if target.layer_type == "vector-tile":
            self._iface.addVectorTileLayer(target.uri, target.name)
        elif target.layer_type == "raster":
            self._iface.addRasterLayer(target.uri, target.name, target.provider)
        else:
            added = self._iface.addVectorLayer(
                target.uri, target.name, target.provider
            )
            if added is None or not added.isValid():
                self._retry_as_tiles(target, added)

    def _retry_as_tiles(self, target: LayerTarget, failed: Any) -> None:
        """A signed-in feature layer QGIS refused: try its tile twin.

        Says why in the plugin log (the reason was being discarded) and
        tells the user what they got, so a layer that opens without an
        attribute table is not a mystery.
        """
        from ..browser.uris import tile_twin_uri

        reason = ""
        try:
            reason = failed.error().summary() if failed is not None else "no layer"
        except Exception:  # pragma: no cover - older API
            reason = ""
        if not reason:
            reason = "QGIS gave no reason"
        _log.warning("OAPIF layer %s did not open: %s", target.name, reason)
        twin = tile_twin_uri(target.uri)
        if twin is None:
            return
        # QGIS 4 adds the refused layer anyway, marked unavailable.
        # Take it out first so the user does not end up with two.
        if failed is not None:
            try:
                from qgis.core import QgsProject  # type: ignore[import-not-found]

                QgsProject.instance().removeMapLayer(failed.id())
            except Exception:
                _log.debug("could not remove the refused layer", exc_info=True)
        tiles = self._iface.addVectorTileLayer(twin, target.name)
        if tiles is not None and getattr(tiles, "isValid", lambda: True)():
            self._iface.messageBar().pushInfo(
                "GratisGIS",
                f"{target.name} was added as fast tiles. QGIS could not read "
                "its features, so there is no attribute table.",
            )

    def _on_results_context_menu(self, pos) -> None:
        """Right-click on a result: the same actions, in the same order,
        as the Browser tree and the Pro add-in."""
        item = self._results.itemAt(pos) or self._results.currentItem()
        if item is None:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(payload, dict):
            return
        profile_name = self._selected_profile_name()
        profile = self._store.get(profile_name) if profile_name else None
        if profile is None:
            return
        try:
            summary = ItemSummary.from_api(payload)
        except Exception:  # pragma: no cover
            return
        self._results.setCurrentItem(item)

        from ..browser.items import (
            open_in_portal_action,
            restore_action,
            sharing_action,
            update_actions,
            usage_action,
        )

        menu = QMenu(self)
        main = menu.addAction(result_main_label(summary.type))
        main.triggered.connect(lambda _c=False: self._on_double_click(item))
        menu.addAction(open_in_portal_action(profile.name, summary, menu))
        menu.addSeparator()
        menu.addAction(sharing_action(profile.name, summary, menu))
        menu.addAction(usage_action(profile.name, summary, menu))
        if _kind(summary.type) == "map":
            for action in update_actions(profile.name, summary, menu):
                menu.addAction(action)
        if _kind(summary.type) == "data_layer":
            menu.addAction(restore_action(profile.name, summary, None, menu))
        menu.addSeparator()
        properties = menu.addAction("Properties...")
        # Lazy import keeps the dialog out of the search-dock module's
        # top-level import graph, so an error in the properties dialog
        # doesn't block opening the dock.
        properties.triggered.connect(lambda _c=False: self._show_properties(profile, summary.id))
        menu.exec(self._results.viewport().mapToGlobal(pos))

    def _show_properties(self, profile: Any, item_id: str) -> None:
        from .item_properties_dialog import ItemPropertiesDialog

        ItemPropertiesDialog(self, profile=profile, item_id=item_id).exec()


def result_main_label(item_type: str | None) -> str:
    """Name of the action a double-click does: a map opens as a whole
    project, everything else is added as a layer."""
    return "Open in QGIS" if _kind(item_type) == "map" else "Add to map"


def _kind(item_type: str | None) -> str:
    """The item type with hyphens read as underscores, as the portal spells it."""
    return (item_type or "").replace("-", "_")


def _format_result_row(item: ItemSummary) -> str:
    # Same words as the Browser tooltip ("Your organization", "Public"),
    # so the two never read as disagreeing about one layer.
    access = ACCESS_LABELS.get(item.access or "", item.access)
    return f"{item.title}  -  {item.type}  ({access})"


def _format_tooltip(item: ItemSummary) -> str:
    parts = [item.title, f"Type: {item.type}", f"Access: {item.access}"]
    if item.description:
        parts.append(item.description)
    if item.tags:
        parts.append("Tags: " + ", ".join(item.tags))
    parts.append(f"Updated: {item.updated_at.isoformat()}")
    return "\n".join(parts)
