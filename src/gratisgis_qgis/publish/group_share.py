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
