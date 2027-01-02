# SPDX-License-Identifier: AGPL-3.0-or-later
"""QGIS Browser-tree items for the GratisGIS plugin.

The tree shape:

    GratisGIS                        (RootItem)
    +-- <connection-name>            (ConnectionItem)
        +-- My Content               (BucketItem, kind="mine")
        +-- Shared with me           (BucketItem, kind="shared")
        +-- Org Content              (BucketItem, kind="org")
        +-- Public                   (BucketItem, kind="public")
            +-- <data_layer item>    (DataLayerItem)
            +-- <map item>           (MapItem)
            +-- ...

QGIS Browser items expand lazily via `createChildren()`. We cache
the fetched item list on the bucket so re-expanding is cheap; a
"Refresh" right-click on the bucket clears the cache and re-pulls.

Drag-to-canvas works automatically because each leaf is a
`QgsLayerItem` with a layer type + URI. Spatial data_layer
sublayers render as vector tiles: public items point at the public
OGC Tiles surface (so a saved project keeps working for anonymous
viewers), while private and org items point at the portal's authed
per-layer MVT route with the connection's layer authcfg attached,
which is what makes non-public layers actually draw. Non-spatial
sublayers ride OGC API Features: the public surface for public
items, the signed-in surface (/api/ogc) for everything else.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from qgis.core import (  # type: ignore[import-not-found]
    QgsDataCollectionItem,
    QgsDataItem,
    QgsLayerItem,
    QgsMimeDataUtils,
)

from gratisgis_client import AuthError, SignInExpiredError
from gratisgis_client.models.item import ItemSummary

from ..auth_bridge import stored_session_state
from ..log import get_logger
from ..portal import MAX_ITEMS, get_client, get_item, list_items
from ..qgis_compat import resolve_enum
from ..settings import ConnectionProfile, ConnectionStore
from .buckets import (
    BucketKind,
    all_buckets,
    filter_for_bucket,
    is_qgis_consumable,
    item_tooltip,
)
from .uris import (
    authed_oapif_uri,
    authed_vector_tile_uri,
    oapif_uri,
    tile_layer_xyz_uri,
    vector_tile_uri,
)

_log = get_logger(__name__)


# -----------------------------------------------------------
# QGIS 3 / QGIS 4 compat for Browser-tree enum constants.
#
# QGIS 3 exposed Fertile / Fast / Populated / Vector / Raster /
# VectorTile as class-level attributes on QgsDataItem and
# QgsLayerItem. QGIS 4 moved them under scoped
# Qgis.BrowserItemCapability / Qgis.BrowserItemType /
# Qgis.BrowserItemState / Qgis.BrowserLayerType enums and dropped
# the class-level shortcuts under strict PyQt6.
#
# The BrowserItemType enum membership also changed: QGIS 4 has
# Collection / Directory / Layer / Error / Favorites / Project /
# Custom / Fields / Field (no NoType). For our leaf-item types
# (GenericItem, _MessageItem) Custom is the right fit -- we're
# not a Layer (not draggable to canvas) but we are a tree node.
#
# Each lookup goes through the shared resolver (qgis_compat),
# scoped Qgis path first, then the old class attr, then fallback
# names. Per-call sites stay readable; future QGIS revisions that
# shuffle enum members again get a clear AttributeError pointing
# at the resolver, not random call sites.
# -----------------------------------------------------------


try:
    from qgis.core import Qgis  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover -- tests don't hit Qgis directly
    Qgis = None  # type: ignore[assignment]

# Use Custom as our leaf-item BrowserItemType: it's the
# documented "non-Directory, non-Layer, plugin-defined node"
# value, present on both QGIS 3 (via QgsDataItem.Custom) and
# QGIS 4 (via Qgis.BrowserItemType.Custom).
_BROWSER_TYPE_NO_TYPE = resolve_enum(
    (getattr(Qgis, "BrowserItemType", None) if Qgis else None, "Custom"),
    (getattr(QgsDataItem, "Type", None), "Custom"),
    (QgsDataItem, "Custom"),
    (QgsDataItem, "NoType"),
)
_BROWSER_CAP_FERTILE = resolve_enum(
    (getattr(Qgis, "BrowserItemCapability", None) if Qgis else None, "Fertile"),
    (QgsDataItem, "Fertile"),
)
_BROWSER_CAP_FAST = resolve_enum(
    (getattr(Qgis, "BrowserItemCapability", None) if Qgis else None, "Fast"),
    (QgsDataItem, "Fast"),
)


def _optional_refresh_cap() -> Any:
    """``RefreshChildrenWhenItemIsRefreshed`` (QGIS 3.26+), or None.

    Without it, refreshing a node keeps any child whose path still
    matches and does not rebuild that child's own children, so signing
    out left the old buckets and their private titles in the tree.
    Older QGIS has no such flag and simply keeps the old behaviour.
    """
    try:
        return resolve_enum(
            (
                getattr(Qgis, "BrowserItemCapability", None) if Qgis else None,
                "RefreshChildrenWhenItemIsRefreshed",
            ),
            (QgsDataItem, "RefreshChildrenWhenItemIsRefreshed"),
        )
    except AttributeError:
        return None


def _caps_with_refresh(base: Any) -> Any:
    """``base`` plus the refresh-children flag when this QGIS has it."""
    extra = _optional_refresh_cap()
    return base if extra is None else base | extra


_POPULATED_STATE = resolve_enum(
    (getattr(Qgis, "BrowserItemState", None) if Qgis else None, "Populated"),
    (QgsDataItem, "Populated"),
)

# Layer-type values for QgsLayerItem construction. QGIS 3.20 moved
# them to the scoped Qgis.BrowserLayerType enum and QGIS 4 under
# strict PyQt6 drops the old QgsLayerItem class-level shortcuts
# (Vector / Raster / VectorTile as class attributes), so every ctor
# call routes through the same resolver as the capability flags
# above instead of touching the unscoped spellings directly.
_LAYER_TYPE_VECTOR = resolve_enum(
    (getattr(Qgis, "BrowserLayerType", None) if Qgis else None, "Vector"),
    (QgsLayerItem, "Vector"),
)
_LAYER_TYPE_RASTER = resolve_enum(
    (getattr(Qgis, "BrowserLayerType", None) if Qgis else None, "Raster"),
    (QgsLayerItem, "Raster"),
)
_LAYER_TYPE_VECTOR_TILE = resolve_enum(
    (getattr(Qgis, "BrowserLayerType", None) if Qgis else None, "VectorTile"),
    (QgsLayerItem, "VectorTile"),
)


# Display labels for the bucket discriminators. The bucket enum
# itself lives in `buckets.py` so the filtering logic can be
# tested without QGIS in the import path; the user-facing labels
# stay here next to the rest of the tree rendering.
_BUCKET_LABELS = {
    BucketKind.MINE: "My Content",
    BucketKind.SHARED: "Shared with me",
    BucketKind.ORG: "Org Content",
    BucketKind.PUBLIC: "Public",
}


class RootItem(QgsDataCollectionItem):
    """The 'GratisGIS' root row in the Browser panel."""

    def __init__(self, parent: QgsDataItem | None, store: ConnectionStore) -> None:
        super().__init__(parent, "GratisGIS", "gratisgis:/")
        self._store = store
        self.setCapabilitiesV2(_BROWSER_CAP_FERTILE | _BROWSER_CAP_FAST)

    def createChildren(self) -> list[QgsDataItem]:
        children: list[QgsDataItem] = []
        for name in self._store.list_names():
            profile = self._store.get(name)
            if profile is None:
                continue
            children.append(ConnectionItem(self, self._store, name))
        if not children:
            children.append(
                _MessageItem(
                    self,
                    "No connections yet. Use 'Manage GratisGIS connections...' "
                    "to add one.",
                )
            )
        return children


class ConnectionItem(QgsDataCollectionItem):
    """One configured portal. Expands into the four scope buckets.

    Holds the connection's NAME and the store, never a
    ``ConnectionProfile``. A profile is a frozen snapshot, and this
    item outlives the state it describes: signing out changes the
    profile but not this node's name or path, and QGIS's refresh keeps
    an existing child whose name and path still match rather than
    replacing it with the one ``createChildren`` just built. So a
    captured profile survives sign-out, the node keeps reporting a
    signed-in connection, and the tree offers private layers to a
    signed-out user. Reading the store on each expand is what makes the
    node describe the connection as it is now.
    """

    def __init__(
        self, parent: QgsDataItem, store: ConnectionStore, name: str
    ) -> None:
        profile = store.get(name)
        super().__init__(
            parent,
            profile.display_label if profile else name,
            f"gratisgis:/{name}",
        )
        self._store = store
        self._name = name
        self.setCapabilitiesV2(
            _caps_with_refresh(_BROWSER_CAP_FERTILE | _BROWSER_CAP_FAST)
        )

    @property
    def profile(self) -> ConnectionProfile | None:
        """The connection as the store has it right now, or None.

        None means the connection was deleted while its node was still
        on screen, which the Browser tree allows: the connection
        manager is a separate dialog and nothing forces a refresh.
        """
        return self._store.get(self._name)

    def createChildren(self) -> list[QgsDataItem]:
        profile = self.profile
        if profile is None:
            return [
                _MessageItem(
                    self,
                    "This connection has been deleted. Refresh the Browser "
                    "panel to remove it.",
                )
            ]
        if not profile.is_discovered:
            return [
                _MessageItem(
                    self,
                    "Connection not signed in yet. Open the connection "
                    "manager to sign in.",
                )
            ]
        if not profile.authcfg_id:
            return [
                _MessageItem(
                    self,
                    "No saved sign-in for this connection. Sign in via the "
                    "connection manager.",
                )
            ]
        return [
            *(
                BucketItem(self, self._store, self._name, kind=kind)
                for kind in all_buckets()
            ),
            GroupsItem(self, self._store, self._name),
        ]


def open_in_portal_action(profile_name: str, item: ItemSummary, parent: object) -> object:
    """The "Open in portal" context-menu action: the item's page in the browser."""
    from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

    action = QAction("Open in portal", parent)

    def launch(_checked: bool = False) -> None:
        from qgis.PyQt.QtCore import QUrl  # type: ignore[import-not-found]
        from qgis.PyQt.QtGui import QDesktopServices  # type: ignore[import-not-found]

        from ..usage import item_page_url

        profile = ConnectionStore().get(profile_name)
        if profile is None:
            return
        QDesktopServices.openUrl(QUrl(item_page_url(profile.portal_url, item.id)))

    action.triggered.connect(launch)
    return action


def portal_actions(profile_name: str, item: ItemSummary, parent: object) -> list[object]:
    """"Open in portal" and a separator, ahead of Sharing and What uses this."""
    from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

    divider = QAction(parent)
    divider.setSeparator(True)
    return [open_in_portal_action(profile_name, item, parent), divider]


def sharing_action(
    profile_name: str, item: ItemSummary, parent: object
) -> object:
    """The "Sharing..." context-menu QAction every portal leaf offers.

    One builder rather than one per class, so the menu wording and the
    fresh-profile rule cannot drift between item types. The profile is
    read from the store at CLICK time, not captured at tree-build
    time: the tree outlives sign-ins and sign-outs.
    """
    from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

    action = QAction("Sharing...", parent)

    def launch(_checked: bool = False) -> None:
        from qgis.utils import iface  # type: ignore[import-not-found]

        from ..portal import get_client
        from ..tasks import run_in_task
        from ..ui.sharing_dialog import SharingDialog

        profile = ConnectionStore().get(profile_name)
        if profile is None or not profile.authcfg_id:
            _log.info("sharing: not signed in to %r", profile_name)
            return
        parent_widget = iface.mainWindow() if iface else None

        # Groups and current shares come from the portal, so they are
        # fetched on a worker before the dialog opens; the dialog
        # itself never talks to the network except on Save.
        def fetch(_handle: object) -> tuple[list, dict[str, str]]:
            client = get_client(profile)
            groups = client.groups.list()
            if profile.user_id:
                # GET /groups also lists org and public groups the person is
                # not in; only their own are offered, as in Publish map.
                try:
                    mine = client.groups.my_group_ids(profile.user_id)
                    groups = [g for g in groups if g.id in mine]
                except Exception as exc:
                    # Better the whole list than a window that will not open.
                    _log.warning("sharing: could not read my groups", exc_info=exc)
            return (groups, client.items.group_shares(item.id))

        def done(result: tuple[list, dict[str, str]]) -> None:
            groups, shared = result
            SharingDialog(
                profile,
                item.id,
                item.title,
                item.access or "private",
                parent_widget,
                groups=[(g.id, g.name) for g in groups],
                shared_groups=shared,
                item_type=item.type,
            ).exec()

        def failed(exc: BaseException) -> None:
            # The audience choice still works without the group list;
            # opening with less is better than not opening.
            _log.warning("sharing: group fetch failed", exc_info=exc)
            SharingDialog(
                profile,
                item.id,
                item.title,
                item.access or "private",
                parent_widget,
            ).exec()

        run_in_task(
            "GratisGIS: load sharing details", fetch, done, failed,
            cancelable=False,
        )

    action.triggered.connect(launch)
    return action


RESTORE_NOT_AVAILABLE = (
    "This portal does not have Restore to a time switched on, or it is too "
    "old to have it. Ask a portal administrator."
)


def restore_problem(
    client: Any, item_id: str, layer_id: str, layer_name: str
) -> str | None:
    """Why Restore to a time cannot open for this layer, or None when it can.

    Says it here rather than sending someone to a portal page that answers
    "not found". Same questions, same words as the ArcGIS Pro add-in.
    """
    from gratisgis_client import PortalError

    try:
        if client.items.restore_available(item_id, layer_id):
            return None
        return RESTORE_NOT_AVAILABLE
    except PortalError as e:
        if e.status == 403:
            return (
                f'Only the owner of "{layer_name}" or a portal administrator '
                "can restore it to an earlier time."
            )
        if e.status == 404:
            return RESTORE_NOT_AVAILABLE
        raise


def restore_page_url(portal_url: str, item_id: str, layer_id: str) -> str:
    """The portal's Restore to a time page for one layer."""
    base = portal_url.rstrip("/")
    return f"{base}/items/{quote(item_id, safe='')}/restore?layer={quote(layer_id, safe='')}"


def usage_action(profile_name: str, item: ItemSummary, parent: object) -> object:
    """The "What uses this..." context-menu action."""
    from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

    action = QAction("What uses this...", parent)

    def launch(_checked: bool = False) -> None:
        from qgis.PyQt.QtWidgets import QMessageBox  # type: ignore[import-not-found]
        from qgis.utils import iface  # type: ignore[import-not-found]

        from ..tasks import format_error, run_in_task
        from ..usage import fetch_usage

        profile = ConnectionStore().get(profile_name)
        window = iface.mainWindow() if iface else None
        if profile is None or not profile.authcfg_id:
            QMessageBox.information(window, "GratisGIS", "Sign in to your GratisGIS portal first.")
            return

        def look(_handle: object) -> str:
            return fetch_usage(get_client(profile), item.id, item.type, format_error)

        def done(usage: object) -> None:
            from ..ui.usage_dialog import UsageDialog

            UsageDialog(window, item.title, item.type, usage, profile.portal_url).exec()

        def failed(exc: BaseException) -> None:
            QMessageBox.warning(window, "GratisGIS", f"Could not look this up: {format_error(exc)}")

        run_in_task("GratisGIS: what uses this", look, done, failed, cancelable=False)

    action.triggered.connect(launch)
    return action


def update_from_project_action(profile_name: str, item: ItemSummary, parent: object) -> object:
    """The "Update from QGIS project..." action on a map."""
    from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

    action = QAction("Update from QGIS project...", parent)

    def launch(_checked: bool = False) -> None:
        from qgis.PyQt.QtWidgets import QMessageBox  # type: ignore[import-not-found]
        from qgis.utils import iface  # type: ignore[import-not-found]

        profile = ConnectionStore().get(profile_name)
        window = iface.mainWindow() if iface else None
        if profile is None or not profile.authcfg_id:
            QMessageBox.information(window, "GratisGIS", "Sign in to your GratisGIS portal first.")
            return
        from ..ui.publish_project_dialog import launch_update_from_project

        launch_update_from_project(iface, profile, item.id, item.title)

    action.triggered.connect(launch)
    return action


def update_actions(profile_name: str, item: ItemSummary, parent: object) -> list[object]:
    """"Update from QGIS project..." only on a map the person owns, as
    the Update map list does; a viewer's update would just fail."""
    profile = ConnectionStore().get(profile_name)
    if profile is None or not profile.user_id or item.owner_id != profile.user_id:
        return []
    return [update_from_project_action(profile_name, item, parent)]


def restore_action(
    profile_name: str,
    item: ItemSummary,
    layer_id: str | None,
    parent: object,
) -> object:
    """The "Restore to a time..." context-menu action for a data layer.

    The screens live in the portal, so this only checks that the page
    will open, says why not if it will not, and opens it in the browser.
    """
    from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

    action = QAction("Restore to a time...", parent)

    def launch(_checked: bool = False) -> None:
        from qgis.PyQt.QtCore import QUrl  # type: ignore[import-not-found]
        from qgis.PyQt.QtGui import QDesktopServices  # type: ignore[import-not-found]
        from qgis.PyQt.QtWidgets import QMessageBox  # type: ignore[import-not-found]
        from qgis.utils import iface  # type: ignore[import-not-found]

        from ..tasks import format_error, run_in_task

        profile = ConnectionStore().get(profile_name)
        window = iface.mainWindow() if iface else None
        if profile is None or not profile.authcfg_id:
            QMessageBox.information(window, "GratisGIS", "Sign in to your GratisGIS portal first.")
            return

        def check(_handle: object) -> tuple[str | None, str]:
            client = get_client(profile)
            chosen = layer_id
            if not chosen:
                layers = _extract_v3_layers(get_item(profile, item.id) or {})
                chosen = str(layers[0]["id"]) if layers else ""
            if not chosen:
                return (f'Could not find the layer in "{item.title}".', "")
            return (restore_problem(client, item.id, chosen, item.title), chosen)

        def done(result: tuple[str | None, str]) -> None:
            problem, chosen = result
            if problem:
                QMessageBox.information(window, "GratisGIS", problem)
                return
            QDesktopServices.openUrl(QUrl(restore_page_url(profile.portal_url, item.id, chosen)))

        def failed(exc: BaseException) -> None:
            QMessageBox.warning(
                window, "GratisGIS", f"Could not open the restore page: {format_error(exc)}"
            )

        run_in_task("GratisGIS: check restore", check, done, failed, cancelable=False)

    action.triggered.connect(launch)
    return action


def _droppable_layer_id(mime_data: object) -> str | None:
    """The project layer id a drop resolves to, or None to refuse.

    A drag from the Layers panel carries QGIS layer URIs whose
    ``layerId`` names the project layer directly. A drag from
    elsewhere in the Browser carries URIs without one; those match
    back to a project layer by source. Only vector layers publish, so
    everything else refuses and QGIS shows the no-drop cursor.
    """
    try:
        uris = QgsMimeDataUtils.decodeUriList(mime_data)
    except Exception:
        _log.debug("undecodable drop", exc_info=True)
        return None
    for uri in uris or []:
        layer_type = str(getattr(uri, "layerType", "") or "")
        if layer_type not in ("", "vector"):
            continue
        layer_id = str(getattr(uri, "layerId", "") or "")
        if layer_id:
            return layer_id
        source = str(getattr(uri, "uri", "") or "")
        if not source:
            continue
        match = _project_vector_layer_by_source(source)
        if match:
            return match
    return None


def _project_vector_layer_by_source(source: str) -> str | None:
    try:
        from qgis.core import QgsProject  # type: ignore[import-not-found]

        for layer in QgsProject.instance().mapLayers().values():
            if layer.source() == source and hasattr(layer, "getFeatures"):
                return str(layer.id())
    except Exception:
        _log.debug("project lookup failed for a drop", exc_info=True)
    return None


class BucketItem(QgsDataCollectionItem):
    """A per-scope folder under a connection. Lazily fetches the
    matching items the first time it expands.

    Carries the connection name rather than a profile, for the reason
    given on ``ConnectionItem``: the bucket's path does not change when
    the user signs out, so QGIS keeps this node across a refresh and a
    captured profile would still be the signed-in one.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        store: ConnectionStore,
        name: str,
        *,
        kind: str,
    ) -> None:
        label = _BUCKET_LABELS.get(kind, kind)
        super().__init__(
            parent,
            label,
            f"gratisgis:/{name}/{kind}",
        )
        self._store = store
        self._name = name
        self._kind = kind
        self.setCapabilitiesV2(_caps_with_refresh(_BROWSER_CAP_FERTILE))

    # ----- drop-to-publish (My Content only) -----
    #
    # Dropping a local vector layer on My Content opens the publish
    # dialog with that layer preselected. The gesture people try
    # first, wired to the flow that already exists; the dialog still
    # owns naming, access, and the actual upload.

    def acceptDrop(self) -> bool:  # QGIS API name
        return self._kind == BucketKind.MINE

    def handleDrop(self, mime_data, _action) -> bool:  # QGIS API name
        if self._kind != BucketKind.MINE:
            return False
        layer_id = _droppable_layer_id(mime_data)
        if layer_id is None:
            return False
        # A drop event runs on the GUI thread, so opening the dialog
        # here is exactly like opening it from the toolbar.
        try:
            from qgis.utils import iface  # type: ignore[import-not-found]

            from ..ui.publish_vector_dialog import PublishLayerDialog

            dlg = PublishLayerDialog(
                iface,
                iface.mainWindow() if iface else None,
                preselect_layer_id=layer_id,
            )
            dlg.exec()
        except Exception:
            _log.exception("drop-to-publish failed to open the dialog")
            return False
        return True

    def createChildren(self) -> list[QgsDataItem]:
        # Bucket discriminator -> list-call shape. The portal's
        # /api/items list endpoint already applies sharing rules
        # server-side, so we only have to add an access filter for
        # the public bucket (which would otherwise dilute with org
        # + private items the user owns) and an owner filter for
        # the My Content bucket. "Shared with me" is approximated
        # as "everything access=org not owned by me" until the
        # share roster is exposed cleanly through the API; the
        # plugin filters client-side.
        profile = self._store.get(self._name)
        # Signed out, or the connection is gone. Checked here rather
        # than left to the client so the row reads as a state the user
        # put the plugin in, not as a red "Failed to load" error: this
        # is what a signed-out tree is supposed to look like.
        if profile is None or not profile.authcfg_id:
            return [_MessageItem(self, "Not signed in.")]
        # The stored tokens, not the pointer (see stored_session_state):
        # an expired or vanished session should read as a sentence with
        # a next step, not as a failed request.
        state = stored_session_state(profile)
        if state != "signed-in":
            return [
                _MessageItem(
                    self,
                    "Your sign-in has expired. Sign in again from "
                    "Manage GratisGIS connections.",
                )
            ]

        try:
            items = list_items(profile)
            truncated = bool(getattr(items, "truncated", False))
        except SignInExpiredError as e:
            # The stored sign-in is certainly no longer good (a revoked or
            # ended session). That is a state the user fixes by signing in.
            _log.warning("BucketItem.createChildren sign-in expired: %s", e)
            return [
                _MessageItem(
                    self,
                    "Your sign-in has expired. Sign in again from "
                    "Manage GratisGIS connections.",
                )
            ]
        except AuthError as e:
            _log.warning("BucketItem.createChildren auth error: %s", e)
            if e.status == 403 and str(e).startswith("Portal "):
                # The portal answered and said no: signing in again would
                # not change that, so show its refusal as it is.
                return [_MessageItem(self, f"Failed to load: {e}")]
            # Network down, the sign-in service restarting, or an odd answer:
            # the stored sign-in may be fine, so do not tell anyone to redo it.
            return [
                _MessageItem(
                    self,
                    "Couldn't reach the portal to check your sign-in. "
                    "Check your connection, then refresh.",
                )
            ]
        except Exception as e:  # pragma: no cover - defensive
            _log.exception("BucketItem.createChildren list failed")
            return [_MessageItem(self, f"Failed to load: {e}")]

        shared_ids: list[str] | None = None
        if self._kind == BucketKind.SHARED:
            shared_ids = _shared_with_me_ids(profile)
        items = list(
            filter_for_bucket(
                items,
                self._kind,
                # The sub claim captured at sign-in; empty for
                # profiles that predate it, in which case the
                # filter falls back to ownership inference.
                caller_id=profile.user_id or None,
                shared_ids=shared_ids,
            )
        )
        # Trim down to types QGIS can actually render. Portal-only
        # surfaces (forms, dashboards, web apps, themes, templates,
        # pick lists, boundaries) get hidden here -- they're real
        # portal items but there's no canvas action for them, so
        # surfacing them in the Browser tree just adds noise.
        items = [i for i in items if is_qgis_consumable(i)]
        if not items:
            return [_MessageItem(self, _empty_bucket_label(self._kind))]

        return _type_group_children(self, profile, items) + _truncation_row(self, truncated)


def _truncation_row(parent: QgsDataItem, truncated: bool) -> list[QgsDataItem]:
    """A last row saying the list was cut short, or nothing."""
    if not truncated:
        return []
    return [
        _MessageItem(
            parent,
            f"Showing the first {MAX_ITEMS} items. Use search to find others.",
        )
    ]


def _type_group_children(
    parent: QgsDataItem, profile: ConnectionProfile, items: list[ItemSummary]
) -> list[QgsDataItem]:
    """One "Data layers (12)" style folder per item type, each holding
    its members sorted by title. Shared by the scope buckets and the
    group folders, so the two read alike."""
    by_type: dict[str, list[ItemSummary]] = {}
    for it in items:
        key = _normalize_type(it.type)
        by_type.setdefault(key, []).append(it)

    children: list[QgsDataItem] = []
    for type_key in sorted(by_type.keys(), key=_type_sort_key):
        group_items = sorted(by_type[type_key], key=lambda i: i.title.lower())
        children.append(
            _TypeGroupItem(
                parent,
                profile,
                type_key=type_key,
                items=group_items,
            )
        )
    return children


def _shared_with_me_ids(profile: ConnectionProfile) -> list[str] | None:
    """Ids the portal says were shared with the caller, or None when
    the portal cannot say (too old to have the route, or a hiccup), in
    which case the caller keeps the old guess rather than showing an
    empty Shared folder."""
    try:
        return get_client(profile).items.shared_with_me_ids()
    except SignInExpiredError:
        raise
    except Exception:
        _log.info("shared-with-me not available; using the access guess", exc_info=True)
        return None


class GroupsItem(QgsDataCollectionItem):
    """"Groups" under a connection: one folder per group the caller can
    see, each holding what has been shared with that group.

    Carries the connection name, not a profile, for the reason given on
    ``ConnectionItem``.
    """

    def __init__(self, parent: QgsDataItem, store: ConnectionStore, name: str) -> None:
        super().__init__(parent, "Groups", f"gratisgis:/{name}/groups")
        self._store = store
        self._connection = name
        self.setCapabilitiesV2(_caps_with_refresh(_BROWSER_CAP_FERTILE))

    def createChildren(self) -> list[QgsDataItem]:
        profile = self._store.get(self._connection)
        problem = _session_problem(profile)
        if problem:
            return [_MessageItem(self, problem)]
        assert profile is not None
        if not profile.user_id:
            return [
                _MessageItem(
                    self,
                    "Sign in again to see your groups. This sign-in does not say who you are.",
                )
            ]
        try:
            client = get_client(profile)
            mine = client.groups.my_group_ids(profile.user_id)
            # GET /groups also lists org and public groups the person is
            # not in; only the ones they belong to are theirs.
            groups = [g for g in client.groups.list() if g.id in mine]
        except Exception as e:
            return [_MessageItem(self, _load_failure_text(e))]
        if not groups:
            return [_MessageItem(self, "You are not in any groups.")]
        return [
            _GroupItem(self, self._store, self._connection, g.id, g.name)
            for g in sorted(groups, key=lambda g: g.name.lower())
        ]


class _GroupItem(QgsDataCollectionItem):
    """One group: the items shared with it, in the same type folders the
    scope buckets use."""

    def __init__(
        self,
        parent: QgsDataItem,
        store: ConnectionStore,
        name: str,
        group_id: str,
        group_name: str,
    ) -> None:
        super().__init__(parent, group_name, f"gratisgis:/{name}/groups/{group_id}")
        self._store = store
        self._connection = name
        self._group_id = group_id
        self.setCapabilitiesV2(_caps_with_refresh(_BROWSER_CAP_FERTILE))

    def createChildren(self) -> list[QgsDataItem]:
        profile = self._store.get(self._connection)
        problem = _session_problem(profile)
        if problem:
            return [_MessageItem(self, problem)]
        assert profile is not None
        try:
            items = list_items(profile, shared_with_group_id=self._group_id)
            truncated = bool(getattr(items, "truncated", False))
        except Exception as e:
            return [_MessageItem(self, _load_failure_text(e))]
        items = [i for i in items if is_qgis_consumable(i)]
        if not items:
            return [_MessageItem(self, "Nothing has been shared with this group.")]
        return _type_group_children(self, profile, items) + _truncation_row(self, truncated)


def _session_problem(profile: ConnectionProfile | None) -> str | None:
    """A sentence for a Browser row when this connection cannot be read
    right now (deleted, not signed in, or its sign-in ended), or None."""
    if profile is None or not profile.authcfg_id:
        return "Not signed in."
    if stored_session_state(profile) != "signed-in":
        return "Your sign-in has expired. Sign in again from Manage GratisGIS connections."
    return None


def _load_failure_text(exc: BaseException) -> str:
    """The Browser row for a failed load, worded like the scope buckets."""
    if isinstance(exc, SignInExpiredError):
        return "Your sign-in has expired. Sign in again from Manage GratisGIS connections."
    if isinstance(exc, AuthError):
        if exc.status == 403 and str(exc).startswith("Portal "):
            return f"Failed to load: {exc}"
        return "Couldn't reach the portal to check your sign-in. Check your connection, then refresh."
    _log.warning("group browse failed: %s", exc)
    return f"Failed to load: {exc}"


def _normalize_type(t: str | None) -> str:
    """Collapse kebab + snake spellings to a single snake key so
    grouping doesn't split data-layer and data_layer into two
    siblings.
    """
    return (t or "unknown").replace("-", "_")


# Group display labels (plural form for the type-group nodes).
# Falls back to a title-cased version of the type for any new type
# the portal grows that we haven't labelled here yet.
_TYPE_GROUP_LABELS: dict[str, str] = {
    "map": "Maps",
    "data_layer": "Data layers",
    "derived_layer": "Derived layers",
    "tile_layer": "Tile layers",
    "basemap": "Basemaps",
    "arcgis_service": "ArcGIS services",
    "wms_service": "WMS services",
    "wfs_service": "WFS services",
    "service": "Connected services",
}


# Sort order for type groups: most-used / most-canvas-relevant on
# top. Anything not in this map sorts after the named entries,
# alphabetically.
_TYPE_GROUP_ORDER: dict[str, int] = {
    "map": 5,
    "data_layer": 10,
    "derived_layer": 20,
    "tile_layer": 30,
    "basemap": 40,
    "arcgis_service": 50,
    "service": 60,
    "wms_service": 70,
    "wfs_service": 80,
}


def _type_sort_key(type_key: str) -> tuple[int, str]:
    """Sort groups by the explicit order first, label alpha second."""
    return (_TYPE_GROUP_ORDER.get(type_key, 1000), type_key)


def _type_group_label(type_key: str, count: int) -> str:
    """Render the user-facing label like 'Data layers (12)'."""
    base = _TYPE_GROUP_LABELS.get(type_key, type_key.replace("_", " ").title())
    return f"{base}  ({count})"


class _TypeGroupItem(QgsDataCollectionItem):
    """A per-type sub-node under a BucketItem. Holds the already-
    fetched, already-bucket-filtered items so expansion is instant
    (no re-fetch).
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        *,
        type_key: str,
        items: list[ItemSummary],
    ) -> None:
        label = _type_group_label(type_key, len(items))
        super().__init__(
            parent,
            label,
            f"{parent.path()}/{type_key}",
        )
        self._profile = profile
        self._items = items
        # Fertile so the user can expand. Fast means "createChildren
        # is instant, run it on the GUI thread"; that holds for every
        # group except basemaps, whose children each need the item's
        # data envelope fetched (see _make_item), so basemap groups
        # keep the Browser worker thread by not claiming Fast.
        caps = _BROWSER_CAP_FERTILE
        # Basemaps and tile layers each need the item's data
        # envelope fetched per child, so they must not claim Fast
        # (which would run createChildren on the GUI thread).
        if type_key not in ("basemap", "tile_layer"):
            caps = caps | _BROWSER_CAP_FAST
        self.setCapabilitiesV2(caps)

    def createChildren(self) -> list[QgsDataItem]:
        children: list[QgsDataItem] = []
        for it in self._items:
            child = _make_item(self, self._profile, it)
            if child is not None:
                children.append(child)
        return children


class DataLayerItem(QgsDataCollectionItem):
    """A v3 data_layer item, rendered as a collection node that
    expands into one child per sublayer.

    Why a collection and not a leaf:

      A v3 ``data_layer`` can carry multiple layers (a polygon
      layer + a related table sublayer, for example: the WV
      Parcels item has ``MasterSurfWV_2025`` + ``ParcelSummary``).
      The portal's OGC controller already publishes one collection
      per layer with id ``<itemId>__<layerKey>``, plus a bare-UUID
      alias for the first layer for v1 back-compat. Surfacing the
      sublayers in the Browser tree means the user sees what's
      actually there instead of silently getting the first layer
      whenever they drag the item.

      Single-layer items still render as a collection with one
      child rather than a special-case leaf: the small extra-click
      cost is worth the consistent UX. The child label uses the
      layer's label (or layer id) so single-layer items still read
      naturally.

    Sublayer discovery is lazy. ``ItemSummary`` (what the items
    list endpoint returns) doesn't include the ``data`` envelope,
    so we fetch the full item on first expand. Subsequent
    expansions reuse QGIS's cached child list.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
    ) -> None:
        super().__init__(
            parent,
            item.title,
            f"gratisgis-data-layer:/{profile.name}/{item.id}",
        )
        self._profile = profile
        self._item = item
        self.setCapabilitiesV2(_BROWSER_CAP_FERTILE)

    @property
    def item(self) -> ItemSummary:
        return self._item

    def actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        return [
            *portal_actions(self._profile.name, self._item, parent),
            sharing_action(self._profile.name, self._item, parent),
            usage_action(self._profile.name, self._item, parent),
            restore_action(self._profile.name, self._item, None, parent),
        ]

    def createChildren(self) -> list[QgsDataItem]:
        full = get_item(self._profile, self._item.id) or {}
        layers = _extract_v3_layers(full)
        if not layers:
            # No layers found in the data envelope. Fall back to
            # the bare-UUID alias the portal exposes for v1 back-
            # compat. One leaf, default label is the item title.
            # No per-layer id exists on those old shapes, so the
            # authed tile route (which needs one) is unavailable
            # and the leaf stays on the public surface.
            return [
                _DataLayerSublayerItem(
                    self,
                    self._profile,
                    self._item,
                    collection_id=self._item.id,
                    label=self._item.title,
                    has_geometry=True,
                    layer_id=None,
                )
            ]
        children: list[QgsDataItem] = []
        for lyr in layers:
            layer_id = str(lyr.get("id") or "")
            if not layer_id:
                continue
            label = str(lyr.get("label") or layer_id)
            collection_id = f"{self._item.id}__{layer_id}"
            # geometryType present means spatial; null/absent means a
            # table, which can't render as MVT. The per-layer
            # featureCount (stamped by ingest) drives the feature-vs-
            # tiles default; see prefers_features.
            has_geometry = isinstance(lyr.get("geometryType"), str) and (
                str(lyr.get("geometryType")) != ""
            )
            raw_count = lyr.get("featureCount")
            feature_count = (
                raw_count
                if isinstance(raw_count, int)
                and not isinstance(raw_count, bool)
                else None
            )
            children.append(
                _DataLayerSublayerItem(
                    self,
                    self._profile,
                    self._item,
                    collection_id=collection_id,
                    label=label,
                    has_geometry=has_geometry,
                    layer_id=layer_id,
                    feature_count=feature_count,
                )
            )
        return children


def _extract_v3_layers(full_item: dict[str, object]) -> list[dict[str, object]]:
    """Pull the v3 layers array out of a full item's data envelope.

    Mirrors `pickV3Layers` in
    `apps/portal-api/src/public/ogc/features.controller.ts`: v3
    items have ``data.version == 3`` and ``data.layers`` is a list
    of ``{id, label?}``. Anything else returns empty so the caller
    falls back to the bare-UUID alias.
    """
    data = full_item.get("data") if isinstance(full_item, dict) else None
    if not isinstance(data, dict):
        return []
    if data.get("version") != 3:
        return []
    layers = data.get("layers")
    if not isinstance(layers, list):
        return []
    out: list[dict[str, object]] = []
    for lyr in layers:
        if isinstance(lyr, dict) and isinstance(lyr.get("id"), str):
            out.append(lyr)
    return out


def _features_uri(
    profile: ConnectionProfile,
    item: ItemSummary,
    collection_id: str,
) -> str:
    """Pick the OGC API Features endpoint for a collection.

    The same public-vs-signed-in rule every other surface applies:
    public items stay on the public root so saved projects keep
    working for anonymous viewers; everything else uses the signed-in
    root with the connection's layer key attached, which is what
    makes a private layer readable as true features at all (portal
    0.9.28+). No key on the profile degrades to the public root,
    where a non-public layer behaves exactly as it did before the
    signed-in surface existed.
    """
    if item.access == "public":
        return oapif_uri(profile.portal_url, collection_id)
    if profile.layer_authcfg_id:
        return authed_oapif_uri(
            profile.portal_url,
            collection_id,
            authcfg_id=profile.layer_authcfg_id,
        )
    return oapif_uri(profile.portal_url, collection_id)


#: Above this many features, a spatial sublayer defaults to vector
#: tiles instead of a real feature layer. OAPIF fetches the viewport's
#: features in pages of 1000, so 50k features at full extent is about
#: 50 background requests: noticeable, workable. WV Parcels at 1.4M
#: would be ~1400 and QGIS chokes long before that. Users expect an
#: added layer to "just have" its attribute table, so everything small
#: enough to load comfortably gets the real thing by default and only
#: the monsters stay on tiles (with the same attribute escape hatch as
#: before). An unknown count reads as huge, not small: the portal only
#: omits it for pre-ingest or legacy layers, where guessing small
#: risks the exact GUI stall the tile default exists to prevent.
FEATURE_DEFAULT_MAX_COUNT = 50_000


def prefers_features(
    has_geometry: bool, feature_count: int | None
) -> bool:
    """Should this sublayer add as a true feature layer by default?"""
    if not has_geometry:
        return True  # tables cannot render as MVT at all
    return (
        feature_count is not None
        and 0 <= feature_count <= FEATURE_DEFAULT_MAX_COUNT
    )


def _spatial_sublayer_uri(
    profile: ConnectionProfile,
    item: ItemSummary,
    *,
    collection_id: str,
    layer_id: str | None,
) -> str:
    """Pick the vector-tile endpoint for a spatial sublayer.

    Public items stay on the public OGC Tiles surface so a project
    file saved with the layer keeps rendering for anonymous viewers
    who never signed in. Anything else uses the portal's authed
    per-layer MVT route with the connection's layer authcfg attached,
    which is what makes private and org layers actually draw instead
    of listing in the tree and rendering empty. Both degradations
    (sign-in could not mint a layer key, or a v1/v2 item with no
    per-layer id for the authed route to address) fall back to the
    public surface, where a non-public layer behaves exactly as it
    did before authed rendering existed.
    """
    if item.access == "public":
        return vector_tile_uri(profile.portal_url, collection_id, extent=item.bbox)
    if profile.layer_authcfg_id and layer_id:
        return authed_vector_tile_uri(
            profile.portal_url,
            item.id,
            layer_id,
            authcfg_id=profile.layer_authcfg_id,
            extent=item.bbox,
        )
    _log.debug(
        "Non-public sublayer %s falls back to the public tiles surface "
        "(layer authcfg present: %s, layer id: %r)",
        collection_id,
        bool(profile.layer_authcfg_id),
        layer_id,
    )
    return vector_tile_uri(profile.portal_url, collection_id, extent=item.bbox)


class _DataLayerSublayerItem(QgsLayerItem):
    """One sublayer leaf under a DataLayerItem.

    The default add is a TRUE feature layer (OGC API Features)
    whenever the layer is small enough to load comfortably: users
    expect an added layer to have a working attribute table, and
    ``prefers_features`` decides using the portal's per-layer
    featureCount. Public items ride the public features surface;
    everything else the signed-in one (/api/ogc, portal 0.9.28+)
    with the connection's layer key attached.

    Layers over ``FEATURE_DEFAULT_MAX_COUNT`` (or with no count)
    keep the MVT vector tile default. Tiles scale to county/state
    extent on layers like WV Parcels (1.4M polygons) where OAPIF
    would issue over a thousand paged requests: the engine
    simplifies geometry and caps features per tile so low-zoom
    tiles complete in sub-second time. Which tile endpoint depends
    on the item's access; see ``_spatial_sublayer_uri``.

    Non-spatial sublayers (tables, ``has_geometry=False``) can't
    render as MVT at all, so they are always feature-backed.

    Each spatial leaf carries the inverse as a context action:
    tile-default layers offer "Add with full attributes",
    feature-default layers offer "Add as fast tiles".
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
        *,
        collection_id: str,
        label: str,
        has_geometry: bool,
        layer_id: str | None,
        feature_count: int | None = None,
    ) -> None:
        self._features_default = prefers_features(
            has_geometry, feature_count
        )
        if self._features_default:
            uri = _features_uri(profile, item, collection_id)
            layer_type = _LAYER_TYPE_VECTOR
            provider_key = "OAPIF"
        else:
            uri = _spatial_sublayer_uri(
                profile, item, collection_id=collection_id, layer_id=layer_id
            )
            layer_type = _LAYER_TYPE_VECTOR_TILE
            provider_key = "vectortile"
        super().__init__(
            parent,
            label,
            f"gratisgis-data-layer-sublayer:/{profile.name}/{collection_id}",
            uri,
            layer_type,
            provider_key,
        )
        self._profile = profile
        self._item = item
        self._collection_id = collection_id
        self._label = label
        self._has_geometry = has_geometry
        self._layer_id = layer_id
        self._provider_key = provider_key

    @property
    def item(self) -> ItemSummary:
        return self._item

    @property
    def collection_id(self) -> str:
        return self._collection_id

    def actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        return [
            *self._base_actions(parent),
            restore_action(self._profile.name, self._item, self._layer_id, parent),
        ]

    def _base_actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        # No sharing entry here: sharing acts on the whole ITEM, and
        # offering it per sublayer would read as per-layer sharing,
        # which the portal does not model. The parent node has it.
        # Each spatial leaf offers the INVERSE of its default, so
        # neither rendering is ever more than a right-click away.
        if not self._has_geometry:
            return []
        from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

        if self._features_default:
            add = QAction("Add as fast tiles", parent)

            def launch_tiles(_checked: bool = False) -> None:
                from qgis.utils import iface  # type: ignore[import-not-found]

                if iface is None:
                    return
                uri = _spatial_sublayer_uri(
                    self._profile,
                    self._item,
                    collection_id=self._collection_id,
                    layer_id=self._layer_id,
                )
                iface.addVectorTileLayer(uri, self._label)

            add.triggered.connect(launch_tiles)
            return [add]

        # Tile-default (huge) layers keep the attribute escape hatch:
        # the same collection as a true feature layer through OGC API
        # Features, with the signed-in surface carrying private items.
        add = QAction("Add with full attributes", parent)

        def launch(_checked: bool = False) -> None:
            from qgis.utils import iface  # type: ignore[import-not-found]

            if iface is None:
                return
            uri = _features_uri(
                self._profile, self._item, self._collection_id
            )
            iface.addVectorLayer(uri, self._label, "OAPIF")

        add.triggered.connect(launch)
        return [add]

    def mimeUris(self) -> list[QgsMimeDataUtils.Uri]:
        u = QgsMimeDataUtils.Uri()
        if self._provider_key == "vectortile":
            u.layerType = "vector-tile"
        else:
            u.layerType = "vector"
        u.providerKey = self._provider_key
        u.uri = self.uri()
        u.name = self._label
        if self._provider_key == "OAPIF":
            u.supportedCrs = ["EPSG:4326"]
            u.supportedFormats = ["application/geo+json"]
        return [u]


class TileLayerItem(QgsLayerItem):
    """A ``tile_layer`` item: a RASTER published as a tile pyramid.

    Always the portal's XYZ tile route, whatever the item is stored as.
    There used to be a second path for COG-backed items that opened the
    file directly through GDAL's ``/vsicurl``, and it had to go.

    A ``/vsicurl`` layer sitting in a saved project deadlocks QGIS on
    open, permanently. QGIS builds providers on a worker thread pool
    during project read and blocks the GUI thread until they all
    finish; a ``/vsicurl`` provider never finishes. Measured, and
    narrow: a local GeoTIFF reads in 0.2s, one ``/vsicurl`` raster
    hangs for good, and it hangs just the same when the host does not
    resolve and when GDAL_HTTP_TIMEOUT is set, so it is a deadlock
    rather than a slow fetch and nothing this plugin does can time it
    out. The only fix available here is to never hand QGIS such a
    layer.

    Two other things fall out of dropping it. The COG route was also
    404ing on the live portal, which serves tiles for every raster
    including the ones stored as COG, so the layers it produced were
    already dead. And GDAL cannot use a QGIS ``authcfg``, so the COG
    path needed the credential installed as a GDAL config option
    instead: a process-wide setting that outlived sign-out and would
    have been sent to any host if its path scoping were ever wrong.
    XYZ goes through QNetworkRequest, so ``authcfg`` just works.

    The efficiency argument for COG was real: range requests fetch only
    the overviews in view. It is worth nothing on a layer that 404s and
    freezes the application.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
        *,
        data: dict[str, object] | None = None,
    ) -> None:
        envelope = data or {}
        # Public items deliberately carry no authcfg so a saved project
        # keeps rendering for viewers who never signed in, matching the
        # rule the vector sublayers follow.
        authcfg = "" if item.access == "public" else profile.layer_authcfg_id
        uri = tile_layer_xyz_uri(
            profile.portal_url,
            item.id,
            authcfg_id=authcfg,
            min_zoom=_int_or(envelope.get("minZoom"), 0),
            max_zoom=_int_or(envelope.get("maxZoom"), 18),
            extent=item.bbox,
        )
        super().__init__(
            parent,
            item.title,
            f"gratisgis-tile-layer:/{profile.name}/{item.id}",
            uri,
            _LAYER_TYPE_RASTER,
            "wms",
        )
        self._item = item
        self._profile_name = profile.name

    @property
    def item(self) -> ItemSummary:
        return self._item

    def actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        return [
            *portal_actions(self._profile_name, self._item, parent),
            sharing_action(self._profile_name, self._item, parent),
            usage_action(self._profile_name, self._item, parent),
        ]

    def mimeUris(self) -> list[QgsMimeDataUtils.Uri]:
        u = QgsMimeDataUtils.Uri()
        u.layerType = "raster"
        # XYZ rasters are served by the wms provider in QGIS.
        u.providerKey = "wms"
        u.name = self._item.title
        u.uri = self.uri()
        return [u]


def _int_or(value: object, fallback: int) -> int:
    """Coerce a JSON number to int, falling back on anything odd."""
    if isinstance(value, bool):
        return fallback
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return fallback
    return fallback


class UnsupportedTileLayerItem(QgsDataItem):
    """A tile_layer with nothing to draw yet, shown but not draggable.

    Every tile_layer the portal is actually serving now draws through
    one XYZ route, so the only case left here is an item whose upload
    or conversion has not produced a file: no ``format`` on its data
    envelope means there is no URI that could work.

    Surfacing it as a plain row with an explanation is the honest
    option. The previous behaviour handed QGIS a layer that failed
    silently, which reads as a broken plugin rather than a layer that
    is not ready.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        item: ItemSummary,
        *,
        reason: str,
    ) -> None:
        super().__init__(
            _BROWSER_TYPE_NO_TYPE,
            parent,
            item.title,
            f"gratisgis-tile-layer-unsupported:/{item.id}",
        )
        self.setToolTip(reason)
        self.setState(_POPULATED_STATE)


class BasemapItem(QgsLayerItem):
    """A portal `basemap` item. Drag adds an XYZ raster layer using
    the tile URL stored on item.data.

    Basemap data envelope shape (from packages/shared-types):
      { "kind": "tile-url", "tileUrl": "https://.../{z}/{y}/{x}",
        "attribution": "..." }

    The item-list endpoint returns only ItemSummary (no data), so
    the full envelope has to be fetched separately. The fetch
    happens in the PARENT'S createChildren (``_make_item``, on the
    Browser worker thread), never here: a network call inside a
    tree-item constructor would run on whatever thread instantiates
    the node, and basemap leaves used to stall the GUI for one HTTP
    round-trip each on expand.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
        *,
        data: dict[str, object] | None,
    ) -> None:
        tile_url = ""
        if isinstance(data, dict):
            tile_url = str(data.get("tileUrl") or "")
        # QGIS's wms provider in XYZ mode needs the tile URL
        # URL-encoded inside the data-source URI. Without encoding,
        # the literal `{z}/{y}/{x}` braces and the `://` confuse the
        # URI key=value parser and QGIS rejects the source with
        # "not a valid or recognized data source".
        uri = (
            f"type=xyz&url={quote(tile_url, safe='')}&zmin=0&zmax=22"
            if tile_url
            else ""
        )
        super().__init__(
            parent,
            item.title,
            f"gratisgis-basemap:/{profile.name}/{item.id}",
            uri,
            _LAYER_TYPE_RASTER,
            "wms",
        )
        self._item = item
        self._profile_name = profile.name

    @property
    def item(self) -> ItemSummary:
        return self._item

    def actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        return [
            *portal_actions(self._profile_name, self._item, parent),
            sharing_action(self._profile_name, self._item, parent),
            usage_action(self._profile_name, self._item, parent),
        ]

    def mimeUris(self) -> list[QgsMimeDataUtils.Uri]:
        u = QgsMimeDataUtils.Uri()
        u.layerType = "raster"
        u.providerKey = "wms"
        u.name = self._item.title
        # Must be self.uri() (the real XYZ data-source URI passed to
        # the QgsLayerItem ctor), NOT self.path() (the Browser-tree
        # node identifier). Sending path() gave the user "gratisgis-
        # basemap:/... is not a valid or recognized data source".
        u.uri = self.uri()
        return [u]


class ServiceItem(QgsDataCollectionItem):
    """A portal ``service`` (Connected Service) item, rendered as a
    collection that expands into one child per sublayer.

    Connected services wrap an ArcGIS REST MapServer or
    FeatureServer endpoint. A MapServer commonly hosts 5-50
    individually addressable sublayers (counties, hydrography,
    roads, ...) and the user wants to add specific layers rather
    than drop the whole service onto the canvas as one opaque
    image.

    Service ``data`` envelope shape:

        {
          "url": "https://server/.../MapServer",
          "layers": [{ "id": "0", "name": "Counties", ... }, ...]
        }

    Each child here uses arcgisfeatureserver if the service is a
    FeatureServer (one layer per featureserver layer id) or
    arcgismapserver pointed at the per-layer URL for a MapServer.
    Layers with no id fall back to the bare service URL.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
    ) -> None:
        super().__init__(
            parent,
            item.title,
            f"gratisgis-service:/{profile.name}/{item.id}",
        )
        self._profile = profile
        self._item = item
        self.setCapabilitiesV2(_BROWSER_CAP_FERTILE)

    @property
    def item(self) -> ItemSummary:
        return self._item

    def actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        return [
            *portal_actions(self._profile.name, self._item, parent),
            sharing_action(self._profile.name, self._item, parent),
            usage_action(self._profile.name, self._item, parent),
        ]

    def createChildren(self) -> list[QgsDataItem]:
        full = get_item(self._profile, self._item.id) or {}
        data = full.get("data") if isinstance(full, dict) else None
        base_url = ""
        layers: list[dict[str, object]] = []
        if isinstance(data, dict):
            base_url = str(data.get("url") or "")
            raw_layers = data.get("layers")
            if isinstance(raw_layers, list):
                layers = [lyr for lyr in raw_layers if isinstance(lyr, dict)]
        if not base_url:
            return [
                _MessageItem(
                    self,
                    "No service URL configured. Open the item in the "
                    "portal to set the endpoint.",
                )
            ]
        is_feature_server = "/FeatureServer" in base_url
        if not layers:
            # No sublayer metadata cached on the item -- fall back
            # to one leaf for the whole service. This is the safe
            # behaviour for services we haven't probed yet.
            return [
                _ServiceSublayerItem(
                    self,
                    self._profile,
                    self._item,
                    label=self._item.title,
                    base_url=base_url,
                    layer_id=None,
                    is_feature_server=is_feature_server,
                )
            ]
        children: list[QgsDataItem] = []
        for lyr in layers:
            # The portal's connected-service data envelope mirrors
            # the ArcGIS REST shape: each layer carries `name`
            # (the layer's id used in REST URLs -- a string number
            # like "0", "1") and `title` (display name). There is
            # no separate `id` field on layers in this envelope, so
            # use `name` as the URL segment and `title` for the
            # tree label, falling back to `name` if no title.
            layer_id_raw = lyr.get("name")
            if layer_id_raw is None or layer_id_raw == "":
                continue
            layer_id = str(layer_id_raw)
            label = str(lyr.get("title") or lyr.get("label") or layer_id)
            children.append(
                _ServiceSublayerItem(
                    self,
                    self._profile,
                    self._item,
                    label=label,
                    base_url=base_url,
                    layer_id=layer_id,
                    is_feature_server=is_feature_server,
                )
            )
        if not children:
            return [_MessageItem(self, "No sublayers found on this service.")]
        return children


class _ServiceSublayerItem(QgsLayerItem):
    """One ArcGIS REST sublayer leaf under a ServiceItem.

    URI construction differs by service type:

      - FeatureServer/N is a first-class endpoint that returns
        features for layer N. QGIS's arcgisfeatureserver provider
        takes the full ``<baseUrl>/<layerId>`` URL.

      - MapServer/N is NOT independently fetchable as a map image;
        only the parent MapServer's ``/export`` endpoint renders
        rasters, and there's no per-layer export. QGIS's
        arcgismapserver provider expects the MapServer ROOT URL
        plus a ``layers='show:N'`` URI key that filters the
        rendered image. Pointing arcgismapserver at /MapServer/N
        directly produces "Network error: Invalid URL" because
        QGIS appends ``/export`` to that path and the server
        rejects the leaf-layer URL.

    ``layer_id`` is None when the sublayer represents the whole
    service (no per-layer metadata to drive a filter); in that
    case we omit the ``layers=`` key and let MapServer return all
    layers / FeatureServer return its default response.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
        *,
        label: str,
        base_url: str,
        layer_id: str | None,
        is_feature_server: bool,
    ) -> None:
        base_root = base_url.rstrip("/")
        if is_feature_server:
            provider = "arcgisfeatureserver"
            layer_type = _LAYER_TYPE_VECTOR
            target_url = (
                f"{base_root}/{layer_id}" if layer_id is not None else base_root
            )
            uri = f"url='{target_url}' crs='EPSG:3857'"
            path_suffix = layer_id if layer_id is not None else "root"
        else:
            provider = "arcgismapserver"
            layer_type = _LAYER_TYPE_RASTER
            # Always point at the MapServer root; filter via layers
            # key. Drop the /N path segment if it slipped in.
            if base_root.rstrip("/").rsplit("/", 1)[-1].isdigit():
                map_root = base_root.rsplit("/", 1)[0]
            else:
                map_root = base_root
            uri = f"url='{map_root}' crs='EPSG:3857'"
            if layer_id is not None:
                uri = f"{uri} layers='show:{layer_id}'"
            path_suffix = layer_id if layer_id is not None else "root"
        super().__init__(
            parent,
            label,
            f"gratisgis-service-sublayer:/{profile.name}/{item.id}/{path_suffix}",
            uri,
            layer_type,
            provider,
        )
        self._profile = profile
        self._item = item
        self._label = label
        self._base_url = base_url
        self._layer_id = layer_id
        self._provider = provider

    @property
    def item(self) -> ItemSummary:
        return self._item

    def mimeUris(self) -> list[QgsMimeDataUtils.Uri]:
        u = QgsMimeDataUtils.Uri()
        u.layerType = (
            "vector" if self._provider == "arcgisfeatureserver" else "raster"
        )
        u.providerKey = self._provider
        u.name = self._label
        u.uri = self.uri()
        return [u]


class GenericItem(QgsDataItem):
    """Catch-all leaf for item types we don't yet expose as
    QGIS-consumable layers (form, dashboard, web_app, ...). Renders
    a row in the tree so the user can see it exists but it isn't
    draggable to the canvas.
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
    ) -> None:
        # QGIS 4 tightened argument typing: the first arg is now
        # the *type* (BrowserItemType, e.g. NoType / Collection /
        # Layer), not the capabilities flag set. QGIS 3 accepted
        # an int there and our old code passed NoCapabilities,
        # which silently worked but became a TypeError on QGIS 4.
        super().__init__(
            _BROWSER_TYPE_NO_TYPE,
            parent,
            f"{item.title}  ({item.type})",
            f"gratisgis-item:/{profile.name}/{item.id}",
        )
        self._item = item
        self._profile_name = profile.name
        self.setState(_POPULATED_STATE)

    def actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        return [
            *portal_actions(self._profile_name, self._item, parent),
            sharing_action(self._profile_name, self._item, parent),
            usage_action(self._profile_name, self._item, parent),
        ]


class MapItem(QgsDataItem):
    """A portal ``map`` item, openable as a full QGIS layer stack.

    Not a QgsLayerItem, because a map is not one layer: opening it
    resolves every reference in the map document and builds a group.
    Double-click and a context-menu action both run the same flow,
    which lives in ``open_map`` (fetch and plan on a worker, build on
    the GUI thread).
    """

    def __init__(
        self,
        parent: QgsDataItem,
        profile: ConnectionProfile,
        item: ItemSummary,
    ) -> None:
        super().__init__(
            _BROWSER_TYPE_NO_TYPE,
            parent,
            item.title,
            f"gratisgis-map:/{profile.name}/{item.id}",
        )
        self._profile_name = profile.name
        self._item = item
        self.setToolTip(
            item_tooltip(item, "Double-click to open this map in QGIS.")
        )
        self.setState(_POPULATED_STATE)

    def _launch(self) -> None:
        # Read the profile fresh rather than holding a snapshot: the
        # credential may have changed since the tree was built, and a
        # stale snapshot is the bug the whole tree was cured of once.
        from qgis.utils import iface  # type: ignore[import-not-found]

        from ..open_map import launch_open_map
        from ..settings import ConnectionStore

        profile = ConnectionStore().get(self._profile_name)
        if profile is None:
            _log.warning("map open: connection %r is gone", self._profile_name)
            return
        launch_open_map(profile, self._item.id, self._item.title, iface)

    def handleDoubleClick(self) -> bool:  # QGIS API name
        self._launch()
        return True

    def actions(self, parent: QgsDataItem) -> list:  # QGIS API name
        from qgis.PyQt.QtWidgets import QAction  # type: ignore[import-not-found]

        action = QAction("Open in QGIS", parent)
        action.triggered.connect(lambda _checked=False: self._launch())
        return [
            action,
            *portal_actions(self._profile_name, self._item, parent),
            sharing_action(self._profile_name, self._item, parent),
            usage_action(self._profile_name, self._item, parent),
            *update_actions(self._profile_name, self._item, parent),
        ]


class _MessageItem(QgsDataItem):
    """Static informational row in the tree. Not draggable, not
    expandable. Used for empty states + load errors.
    """

    def __init__(self, parent: QgsDataItem, message: str) -> None:
        super().__init__(_BROWSER_TYPE_NO_TYPE, parent, message, "")
        self.setState(_POPULATED_STATE)


# -----------------------------------------------------------
# Leaf-item routing helpers (filtering lives in buckets.py)
# -----------------------------------------------------------


def _empty_bucket_label(kind: str) -> str:
    if kind == BucketKind.MINE:
        return "No items yet. Publish a layer or save one in the portal."
    if kind == BucketKind.SHARED:
        return "Nothing shared with you yet."
    if kind == BucketKind.ORG:
        return "No org-shared items."
    if kind == BucketKind.PUBLIC:
        return "No public items."
    return "Empty."


def _make_item(
    parent: QgsDataItem,
    profile: ConnectionProfile,
    item: ItemSummary,
) -> QgsDataItem | None:
    """Pick the right leaf class for an item's type.

    Accepts both the kebab-case spellings the portal currently
    emits (``data-layer``, ``tile-layer``, ``web-app``) and the
    historical snake_case spellings the older schema used
    (``data_layer``, ``tile_layer``, ``web_app``). Anything we
    don't have a dedicated class for renders through the generic
    leaf so the user can at least see the item exists.
    """
    # Normalize hyphens to underscores so a single comparison
    # handles both shapes.
    t = (item.type or "").replace("-", "_")
    node = _routed_item(parent, profile, item, t)
    # One tooltip rule for the whole tree: leaves that set their own
    # (the map's double-click hint, an unready tile layer's reason)
    # keep it; everything else gets the metadata card. hasattr guard
    # because _make_item also returns None for hidden types.
    if node is not None and hasattr(node, "toolTip") and not node.toolTip():
        node.setToolTip(item_tooltip(item))
    return node


def _routed_item(
    parent: QgsDataItem,
    profile: ConnectionProfile,
    item: ItemSummary,
    t: str,
) -> QgsDataItem | None:
    if t == "data_layer":
        return DataLayerItem(parent, profile, item)
    if t == "tile_layer":
        # Like basemaps, the format lives in the data envelope the list
        # payload omits, and the choice of provider depends on it, so
        # fetch here (parent's createChildren, Browser worker thread)
        # rather than in the leaf constructor.
        full = get_item(profile, item.id) or {}
        raw = full.get("data") if isinstance(full, dict) else None
        data = raw if isinstance(raw, dict) else {}
        # `format` is the field that says what is actually being
        # served, so it alone decides the provider. processingState is
        # NOT a readiness gate: the portal keeps serving a file through
        # every non-terminal state (`tiling` and `building` serve the
        # previous file, `tiling-failed` falls back to the COG), and
        # the state for a finished pyramid is `pmtiles-ready` rather
        # than `ready`. Gating on state == 'ready' therefore hid every
        # PMTiles layer behind a "still being prepared" row while the
        # tiles were sitting there ready to serve.
        # The format no longer picks a provider: everything served goes
        # through the XYZ route. It still gates readiness, because an
        # item with no format has no file to serve yet.
        fmt = str(data.get("format") or "").lower()
        if fmt in ("cog", "pmtiles"):
            return TileLayerItem(parent, profile, item, data=data)
        # No format means nothing is being served yet, which is the one
        # case worth blocking on. Name the state when we have it so the
        # row says "still uploading" rather than something cryptic.
        state = str(data.get("processingState") or "").lower()
        return UnsupportedTileLayerItem(
            parent,
            item,
            reason=(
                f"This layer is not ready to draw yet (status: {state})."
                if state
                else "This layer has no tile file on the portal yet."
            ),
        )
    if t == "basemap":
        # The tile URL lives in the item's data envelope, which the
        # list payload does not carry. Fetch it HERE: _make_item runs
        # inside the parent group's createChildren, and basemap
        # groups deliberately drop the Fast capability so QGIS calls
        # that on the Browser worker thread. The leaf constructor
        # stays network-free and safe on any thread.
        full = get_item(profile, item.id) or {}
        raw = full.get("data") if isinstance(full, dict) else None
        return BasemapItem(
            parent, profile, item, data=raw if isinstance(raw, dict) else None
        )
    # Connected services: today every "service" item on prod is an
    # ArcGIS REST MapServer; the dedicated *_service legacy types
    # also flow through the same handler since they all carry a
    # `url` data field. WFS / WMS specialisation can split out once
    # the dispatch grows; for now ServiceItem auto-detects
    # MapServer vs FeatureServer via the URL suffix.
    if t in ("service", "arcgis_service", "wms_service", "wfs_service"):
        return ServiceItem(parent, profile, item)
    if t == "map":
        return MapItem(parent, profile, item)
    # Generic display for every other type the portal returns. The
    # Browser tree shows them with a default icon; double-click goes
    # to the item-properties dialog instead of an add-to-canvas
    # action that wouldn't apply.
    return GenericItem(parent, profile, item)
