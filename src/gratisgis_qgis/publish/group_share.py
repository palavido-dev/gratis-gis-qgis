# SPDX-License-Identifier: AGPL-3.0-or-later
"""Share a just-published item with groups.

The portal is the judge of who may share with which group, so a refusal
for one group must not undo a publish that already worked. Failures are
returned, not raised, and the dialogs say which groups did not take.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any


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


CHECK_FAILED = "\0check-failed"
"""Marker title: the layers the map uses could not be looked up."""


def open_layers_for_groups(
    client: Any,
    item_id: str,
    group_ids: Iterable[str],
    layer_item_ids: Iterable[str] = (),
) -> list[tuple[str, list[str]]]:
    """Make the map's layers openable by the groups it was shared with.

    A group given a map but not the private layers it draws sees the
    map without them. Each layer that is not already Your organization
    or Public, and not shared with a group, is shared with it. A layer
    the portal would not answer for counts as not openable. Returns
    ``(group id, [layer titles])`` for what could not be done; never
    raises, and never undoes the publish. ``layer_item_ids`` are the
    layers named in the map's own data: one the portal did not list as
    a dependency (it lists only what the caller can see) is not done,
    and a failed dependency lookup marks every layer as not checked
    (shown as ``CHECK_FAILED`` under each group).
    """
    groups = list(dict.fromkeys(group_ids))
    if not groups:
        return []
    try:
        deps = client.items.dependencies(item_id)
    except Exception:
        return [(g, [CHECK_FAILED]) for g in groups]
    not_done: dict[str, list[str]] = {}
    listed = {str(d.get("id")) for d in deps}
    for missing_id in dict.fromkeys(layer_item_ids):
        if missing_id and missing_id not in listed:
            for group in groups:
                not_done.setdefault(group, []).append(missing_id)
    for dep in deps:
        if dep.get("access") in ("org", "public"):
            continue
        dep_id = str(dep.get("id") or "")
        if not dep_id:
            continue
        title = str(dep.get("title") or dep_id)
        try:
            shared = set(client.items.list_group_shares(dep_id))
        except Exception:
            shared = set()
        for group in groups:
            if group in shared:
                continue
            try:
                client.items.share_with_group(dep_id, group)
            except Exception:
                not_done.setdefault(group, []).append(title)
    return list(not_done.items())


def cannot_open_text(
    not_done: Iterable[tuple[str, list[str]]], names: dict[str, str] | None = None
) -> str:
    """The Pro add-in's lines for layers a group still cannot open."""
    lines = []
    for group_id, titles in not_done:
        group = (names or {}).get(group_id, group_id)
        if titles == [CHECK_FAILED]:
            lines.append(
                "Could not check the layers the map uses. "
                f"People in {group} may not be able to open them."
            )
            continue
        if len(titles) == 1:
            tail = f"this layer the map uses, so they would see the map without it: {titles[0]}."
        else:
            shown = ", ".join(titles[:5])
            more = f" and {len(titles) - 5} more" if len(titles) > 5 else ""
            tail = (
                "these layers the map uses, so they would see the map "
                f"without them: {shown}{more}."
            )
        lines.append(f"Not done: People in {group} cannot open {tail}")
    return "\n".join(lines)
