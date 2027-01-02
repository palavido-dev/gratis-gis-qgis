# SPDX-License-Identifier: AGPL-3.0-or-later
"""Items endpoint: list, get, create, update, delete, sharing."""

from __future__ import annotations

import builtins
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from gratisgis_client.models.item import (
    Item,
    ItemList,
    ItemSharingScope,
    ItemSummary,
    ItemType,
)

if TYPE_CHECKING:
    from gratisgis_client.http import PortalHttp


class ItemsEndpoint:
    """Wrapper over ``/api/items`` and related routes.

    All methods block on the network. The endpoint does not cache;
    that's the plugin's responsibility (Layer 5 in the architecture).
    """

    def __init__(self, http: PortalHttp) -> None:
        self._http = http

    def list(
        self,
        *,
        types: list[ItemType] | None = None,
        access: ItemSharingScope | None = None,
        folder_id: str | None = None,
        owner_id: str | None = None,
        shared_with_group_id: str | None = None,
        query: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        offset: int = 0,
    ) -> ItemList:
        """List items the caller can see.

        Server applies sharing rules automatically; this returns the
        union of (private items you own) + (org items in your org) +
        (public items) intersected with type filters.
        """
        params: dict[str, Any] = {"limit": limit}
        if types:
            params["type"] = list(types)
        if access:
            params["access"] = access
        if folder_id:
            params["folderId"] = folder_id
        if owner_id:
            params["ownerId"] = owner_id
        if shared_with_group_id:
            params["sharedWithGroupId"] = shared_with_group_id
        if query:
            params["q"] = query
        if cursor:
            params["cursor"] = cursor
        if offset:
            # The portal pages by offset; ``cursor`` is ignored by it.
            params["offset"] = offset
        body = self._http.request_json("GET", "/items", params=params)
        # Portal returns either a bare array or a paginated object.
        # Normalize both into ItemList so callers don't have to care.
        if isinstance(body, list):
            return ItemList(items=[ItemSummary.from_api(it) for it in body])
        return ItemList.from_api(body)

    def shared_with_me_ids(self) -> builtins.list[str]:
        """Ids of the items other people shared with the caller, directly
        or through a group (GET /items/shared-with-me).

        The portal sends titles and types only, so this is used to pick
        out of the full list rather than to build rows. Raises
        ``PortalError`` on a portal too old to have the route.
        """
        body = self._http.request_json("GET", "/items/shared-with-me")
        rows = body if isinstance(body, builtins.list) else []
        return [str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id")]

    def restore_available(self, item_id: str, layer_id: str) -> bool:
        """Whether Restore to a time can open for this layer.

        The portal answers 404 while the feature is off (and on a portal
        too old to have it) and 403 to anyone but the layer's owner or an
        administrator; both raise ``PortalError`` with that status.
        """
        body = self._http.request_json(
            "GET",
            f"/items/{quote(item_id, safe='')}/layers/{quote(layer_id, safe='')}"
            "/restore/available",
        )
        return isinstance(body, dict) and body.get("available") is True

    def get(self, item_id: str) -> Item:
        """Fetch a single item envelope by id."""
        body = self._http.request_json("GET", f"/items/{item_id}")
        return Item.from_api(body)

    def get_raw(self, item_id: str) -> dict[str, Any]:
        """The item exactly as the portal sent it (``data`` and the
        ``updatedAt`` string untouched), for a read-modify-write."""
        body = self._http.request_json("GET", f"/items/{quote(item_id, safe='')}")
        return body if isinstance(body, dict) else {}

    def can_edit(self, item_id: str) -> bool | None:
        """Whether the signed-in user may edit this item's data.

        Reads the portal's own decision (``GET /items/:id/permissions``)
        rather than guessing from ownership. ``None`` when the answer is
        not a plain boolean, so callers can treat "unknown" as "try it".
        """
        body = self._http.request_json("GET", f"/items/{item_id}/permissions")
        value = body.get("canEdit") if isinstance(body, dict) else None
        return value if isinstance(value, bool) else None

    def create(
        self,
        *,
        type: ItemType,
        title: str,
        data: dict[str, Any],
        description: str | None = None,
        # builtins.list because the surrounding class shadows `list`
        # with a method of that name; the shadowing only affects
        # annotations parsed after the method definition.
        tags: builtins.list[str] | None = None,
        access: ItemSharingScope = "private",
    ) -> Item:
        """Create a new item.

        ``data`` is the type-specific payload. For ``data_layer``,
        that's the multi-layer schema envelope; for ``map``, the
        web-map JSON; and so on. Endpoint-level helpers for the
        common types land in Phase 1.
        """
        body = self._http.request_json(
            "POST",
            "/items",
            json={
                "type": type,
                "title": title,
                "data": data,
                **({"description": description} if description is not None else {}),
                **({"tags": tags} if tags is not None else {}),
                "access": access,
            },
        )
        return Item.from_api(body)

    def update(
        self,
        item_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        tags: builtins.list[str] | None = None,
        data: dict[str, Any] | None = None,
        access: ItemSharingScope | None = None,
        expected_updated_at: str | None = None,
    ) -> Item:
        """Partial update of item fields.

        ``expected_updated_at`` (the ``updatedAt`` read earlier) makes the
        portal answer 409 when the item changed since, instead of the
        last write silently winning.
        """
        patch: dict[str, Any] = {}
        if title is not None:
            patch["title"] = title
        if description is not None:
            patch["description"] = description
        if tags is not None:
            patch["tags"] = tags
        if data is not None:
            patch["data"] = data
        if access is not None:
            patch["access"] = access
        if expected_updated_at is not None:
            patch["expectedUpdatedAt"] = expected_updated_at
        body = self._http.request_json("PATCH", f"/items/{item_id}", json=patch)
        return Item.from_api(body)

    def dependents(self, item_id: str) -> builtins.list[dict[str, Any]]:
        """Items that use this one (GET /items/ID/dependents), limited to
        what the caller may open. Rows carry id, type, title, access."""
        body = self._http.request_json("GET", f"/items/{quote(item_id, safe='')}/dependents")
        return [r for r in body if isinstance(r, dict)] if isinstance(body, list) else []

    def collection_use(self, item_id: str) -> dict[str, Any]:
        """Data collections that follow this map (GET /items/ID/collection-use):
        ``{"count": n, "collections": [{"id", "title"}]}``. Editors only."""
        body = self._http.request_json("GET", f"/items/{quote(item_id, safe='')}/collection-use")
        return body if isinstance(body, dict) else {}

    def dependencies(self, item_id: str) -> builtins.list[dict[str, Any]]:
        """Items this item uses, e.g. the data layers of a map
        (GET /items/ID/dependencies). Rows carry id, type, title, access."""
        body = self._http.request_json("GET", f"/items/{quote(item_id, safe='')}/dependencies")
        return [r for r in body if isinstance(r, dict)] if isinstance(body, list) else []

    def group_shares(self, item_id: str) -> dict[str, str]:
        """Groups this item is shared with, as ``{group id: permission}``.

        Read off the full item payload, which carries every share row;
        user-principal shares are left out because the plugin surface
        (today) manages group shares only. Permission is the portal's
        word: ``view``, ``edit`` or ``admin`` ("" when it sent none).
        """
        body = self._http.request_json("GET", f"/items/{item_id}")
        payload = body if isinstance(body, dict) else {}
        shares = payload.get("shares")
        out: dict[str, str] = {}
        for share in shares if isinstance(shares, list) else []:
            if not isinstance(share, dict) or share.get("principalType") != "group":
                continue
            principal = str(share.get("principalId") or "")
            if principal and principal not in out:
                out[principal] = str(share.get("permission") or "")
        return out

    def list_group_shares(self, item_id: str) -> builtins.list[str]:
        """Group ids this item is currently shared with."""
        return builtins.list(self.group_shares(item_id))

    def share_with_group(
        self, item_id: str, group_id: str, *, permission: str | None = None
    ) -> None:
        """Grant a group access to an item.

        The portal upserts, so re-sharing an already-shared group is
        safe, and the portal is the enforcer of who may share at all.

        ``permission`` is sent only when given. Left out, a new share is
        view and an existing one keeps its tier, so sharing again never
        lowers an edit share to view.
        """
        body: dict[str, str] = {"principalType": "group", "principalId": group_id}
        if permission is not None:
            body["permission"] = permission
        self._http.request_json("POST", f"/items/{item_id}/share", json=body)

    def unshare_with_group(self, item_id: str, group_id: str) -> None:
        self._http.request_json(
            "DELETE",
            f"/items/{item_id}/share",
            json={"principalType": "group", "principalId": group_id},
        )

    def delete(self, item_id: str) -> None:
        """Soft-delete an item (moves to trash, can be restored)."""
        self._http.request_json("DELETE", f"/items/{item_id}")
