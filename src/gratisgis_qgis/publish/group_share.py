# SPDX-License-Identifier: AGPL-3.0-or-later
"""Share a just-published item with groups.

The portal is the judge of who may share with which group, so a refusal
for one group must not undo a publish that already worked. Failures are
returned, not raised, and the dialogs say which groups did not take.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from gratisgis_client.errors import PortalError


def share_item_with_groups(
    client: Any, item_id: str, group_ids: Iterable[str] | None
) -> list[str]:
    """Share ``item_id`` with each group; return the ids that failed."""
    failed: list[str] = []
    for group_id in dict.fromkeys(group_ids or []):
        try:
            client.items.share_with_group(item_id, group_id)
        except Exception:
            failed.append(group_id)
    return failed


def share_failure_text(
    failed: Iterable[str], names: dict[str, str] | None = None
) -> str:
    """One sentence for groups that did not take the share, or ''."""
    labels = [(names or {}).get(g, g) for g in failed]
    if not labels:
        return ""
    return (
        "It was published, but could not be shared with: "
        + ", ".join(labels)
        + '. Use "Sharing..." on the item to try again.'
    )


CANNOT_SEE = "a layer you cannot open yourself"
"""Title for a layer the portal would not even describe to the publisher."""

ClosedLayers = dict[str, list[tuple[str, str]]]
"""Group id -> [(layer item id, layer title)] the group cannot open."""


def map_layer_item_ids(data: Any) -> list[str]:
    """Portal items a map's own layer list draws from."""
    out: list[str] = []
    layers = data.get("layers") if isinstance(data, dict) else None
    for layer in layers if isinstance(layers, list) else []:
        source = layer.get("source") if isinstance(layer, dict) else None
        item_id = source.get("itemId") if isinstance(source, dict) else None
        if isinstance(item_id, str) and item_id:
            out.append(item_id)
    return out


def closed_layers_for_groups(
    client: Any, layer_item_ids: Iterable[str], group_ids: Iterable[str]
) -> ClosedLayers:
    """Which of a map's layers each group could not open. Read only.

    A layer opens for everyone when it is Your organization or Public,
    and for a group it is shared with. A layer the portal would not
    answer for counts as not openable (shown by its id). Nothing is
    changed here: the person is shown the result and decides.
    """
    groups = list(dict.fromkeys(group_ids))
    closed: ClosedLayers = {}
    if not groups:
        return closed
    for layer_id in dict.fromkeys(i for i in layer_item_ids if i):
        title = CANNOT_SEE
        shared: set[str] = set()
        try:
            item = client.items.get(layer_id)
            title = str(item.title or layer_id)
            if item.access in ("org", "public"):
                continue
            shared = set(client.items.list_group_shares(layer_id))
        except PortalError as exc:
            # The portal answered that this person may not see it (or
            # it is gone): that reads as closed. Anything else, such as
            # the network dropping, is a failed check and is raised.
            if exc.status not in (403, 404):
                raise
            shared = set()
        for group in groups:
            if group not in shared:
                closed.setdefault(group, []).append((layer_id, title))
    return closed


def share_closed_layers(
    client: Any, closed: ClosedLayers
) -> list[tuple[str, list[str]]]:
    """Share each layer with its group. Returns what the portal refused
    as ``(group id, [layer titles])``; never raises."""
    refused: dict[str, list[str]] = {}
    for group, layers in closed.items():
        for layer_id, title in layers:
            try:
                client.items.share_with_group(layer_id, group)
            except Exception:
                refused.setdefault(group, []).append(title)
    return list(refused.items())


@dataclass(frozen=True)
class ShareQuestion:
    """The question before opening a map's closed layers to a group."""

    heading: str
    line: str
    details: str
    share_label: str
    skip_label: str = "Don't share"


def closed_layers_question(group: str, titles: list[str]) -> ShareQuestion:
    """Pro's words: a heading, one line, the rest behind Details."""
    shown = ", ".join(titles[:5]) + (f" and {len(titles) - 5} more" if len(titles) > 5 else "")
    if len(titles) == 1:
        return ShareQuestion(
            heading=f"Share this layer with {group}?",
            line=f"People in {group} can't open it yet: {shown}.",
            details=(
                "If you don't share, it stays as it is and the group sees the map without it."
            ),
            share_label="Share layer",
        )
    return ShareQuestion(
        heading=f"Share {len(titles)} layers with {group}?",
        line=f"People in {group} can't open them yet: {shown}.",
        details=(
            "If you don't share, they stay as they are and the group sees the map without them."
        ),
        share_label="Share layers",
    )


def check_failed_text(group_names: list[str], why: str) -> str:
    """Nothing was published because the layer check could not be done."""
    who = ", ".join(group_names) or "the groups"
    return (
        f"Could not check whether {who} can open the layers already on the portal "
        f"({why.rstrip('.')}), so nothing was published."
    )


def sharing_check_failed_text(group_names: list[str], why: str) -> str:
    """The Sharing window could not check the map's layers, so it saved nothing."""
    who = ", ".join(group_names) or "the groups"
    return (
        f"Could not check whether {who} can open the layers of this map "
        f"({why.rstrip('.')}), so nothing was changed."
    )


def left_as_they_were_text(group: str, titles: list[str]) -> str:
    return "Left as they were, as you chose: " + cannot_open_sentence(group, titles)


def cannot_open_sentence(group: str, titles: list[str]) -> str:
    """The Pro add-in's sentence for layers a group cannot open."""
    if len(titles) == 1:
        tail = f"this layer the map uses, so they would see the map without it: {titles[0]}."
    else:
        shown = ", ".join(titles[:5])
        more = f" and {len(titles) - 5} more" if len(titles) > 5 else ""
        tail = (
            "these layers the map uses, so they would see the map "
            f"without them: {shown}{more}."
        )
    return f"People in {group} cannot open {tail}"


def share_question(group: str, count: int) -> str:
    return f"Share it with {group} too?" if count == 1 else f"Share them with {group} too?"


def cannot_open_text(
    not_done: Iterable[tuple[str, list[str]]], names: dict[str, str] | None = None
) -> str:
    """Lines for layers a group still cannot open, each starting
    "Not done: " like the Pro add-in."""
    return "\n".join(
        "Not done: " + cannot_open_sentence((names or {}).get(g, g), titles)
        for g, titles in not_done
    )


def layers_closed_to_everyone(
    client: Any, layer_item_ids: Iterable[str], access: str
) -> list[str]:
    """Titles of layers a map opened to the organization or the public
    would not show. Each layer is judged by its own setting: only
    "public" opens to the public, and "org" or "public" to the
    organization. Read only; a layer the portal will not describe reads
    as ``CANNOT_SEE``. Raises when the portal cannot be asked at all."""
    if access not in ("org", "public"):
        return []
    open_values = ("public",) if access == "public" else ("org", "public")
    titles: list[str] = []
    for layer_id in dict.fromkeys(i for i in layer_item_ids if i):
        try:
            item = client.items.get(layer_id)
        except PortalError as exc:
            if exc.status in (403, 404):
                titles.append(CANNOT_SEE)
                continue
            raise
        if item.access not in open_values:
            titles.append(str(item.title or layer_id))
    return titles


def cannot_open_for_access_text(access: str, titles: list[str]) -> str:
    """The Pro add-in's "Not done" line for an org or public map."""
    if not titles:
        return ""
    who = "Anyone on the internet" if access == "public" else "Everyone in your organization"
    many = len(titles) > 1
    shown = ", ".join(titles[:5]) + (f" and {len(titles) - 5} more" if len(titles) > 5 else "")
    return (
        f"Not done: {who} cannot open {'these layers' if many else 'this layer'} the map uses, "
        f"so they would see the map without {'them' if many else 'it'}: {shown}."
    )
