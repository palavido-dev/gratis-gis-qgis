# SPDX-License-Identifier: AGPL-3.0-or-later
"""The "Also share with these groups" tick boxes the publish dialogs share.

Same label as the Sharing dialog. The boxes are filled after the
portal answers, so a slow or failed group lookup never blocks publishing.
"""
from __future__ import annotations

from typing import Any

from qgis.PyQt.QtWidgets import QCheckBox, QLabel, QVBoxLayout, QWidget

from ..portal import get_client
from ..tasks import run_in_task

GROUPS_LABEL = "Also share with these groups:"


def make_group_box(parent: QWidget | None = None) -> tuple[QWidget, QVBoxLayout]:
    """An empty, hidden container. Show it once there are groups."""
    box = QWidget(parent)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    box.setVisible(False)
    return box, layout


def fill_group_box(
    box: QWidget,
    layout: QVBoxLayout,
    groups: list[tuple[str, str]],
    boxes: list[tuple[str, Any]],
) -> None:
    """Replace the tick boxes with ``groups`` (id, name); hide if none."""
    for _gid, old in boxes:
        layout.removeWidget(old)
        old.deleteLater()
    boxes.clear()
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget() if item is not None else None
        if widget is not None:
            widget.deleteLater()
    if not groups:
        box.setVisible(False)
        return
    layout.addWidget(QLabel(GROUPS_LABEL))
    for group_id, name in groups:
        check = QCheckBox(name)
        layout.addWidget(check)
        boxes.append((group_id, check))
    box.setVisible(True)


def chosen_group_ids(boxes: list[tuple[str, Any]]) -> list[str]:
    return [gid for gid, check in boxes if check.isChecked()]


def load_groups(profile: Any, on_groups: Any) -> None:
    """Fetch the caller's groups off the GUI thread; quiet on failure."""

    def fetch(_handle: Any) -> list[tuple[str, str]]:
        if not profile.user_id:
            return []
        client = get_client(profile)
        # GET /groups also lists org and public groups the person is not
        # in; only their own are offered as places to share to.
        mine = client.groups.my_group_ids(profile.user_id)
        return sorted(
            ((g.id, g.name) for g in client.groups.list() if g.id in mine),
            key=lambda p: p[1].lower(),
        )

    run_in_task(
        "GratisGIS: load groups",
        fetch,
        on_groups,
        lambda _exc: on_groups([]),
        cancelable=False,
    )
