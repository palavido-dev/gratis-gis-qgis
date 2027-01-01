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


def layers_groups_cannot_open(
    client: Any, item_id: str, group_ids: Iterable[str]
) -> list[tuple[str, list[str]]]:
    """Layers of a map that some chosen group has no way to open.

    A group that is given a map but not the private layers it draws
    sees an empty map. Only layers that are Private need checking:
    organization and public layers open for every member. Returns
    ``(layer title, [group ids])`` pairs. Best effort: a lookup that
    fails leaves that layer out rather than blocking anything.
    """
    groups = list(dict.fromkeys(group_ids))
    if not groups:
        return []
    try:
        deps = client.items.dependencies(item_id)
    except Exception:
        return []
    out: list[tuple[str, list[str]]] = []
    for dep in deps:
        if dep.get("access") in ("org", "public"):
            continue
        dep_id = str(dep.get("id") or "")
        if not dep_id:
            continue
        try:
            shared = set(client.items.list_group_shares(dep_id))
        except Exception:
            continue
        missing = [g for g in groups if g not in shared]
        if missing:
            out.append((str(dep.get("title") or dep_id), missing))
    return out


def cannot_open_text(
    blocked: Iterable[tuple[str, list[str]]], names: dict[str, str] | None = None
) -> str:
    """One paragraph for layers a group cannot open, or ''."""
    lines = []
    for title, groups in blocked:
        who = ", ".join((names or {}).get(g, g) for g in groups)
        lines.append(f'"{title}": {who}')
    if not lines:
        return ""
    return (
        "These groups cannot open some of the map's layers, so they will "
        "see those layers empty. Share the layers with them too.\n"
        + "\n".join(lines)
    )
