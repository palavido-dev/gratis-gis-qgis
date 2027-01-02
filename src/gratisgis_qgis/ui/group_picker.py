# SPDX-License-Identifier: AGPL-3.0-or-later
"""The "Also share with these groups" tick boxes the publish dialogs share.

Same label as the Sharing dialog. The boxes are filled after the
portal answers, so a slow or failed group lookup never blocks publishing.
"""
from __future__ import annotations

from typing import Any

from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..portal import get_client
from ..tasks import run_in_task

GROUPS_LABEL = "Also share with these groups:"

FIND_AT = 8
"""With more groups than this a "Find a group" box appears."""

SCROLL_AT = 8
"""With more groups than this the list scrolls instead of growing."""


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
    add_group_checks(layout, groups, (), boxes)
    box.setVisible(True)


def filter_boxes(boxes: list[tuple[str, Any]], text: str) -> None:
    """Show only the groups whose name contains ``text`` (any case).

    Hidden boxes keep their ticks, so what is chosen never changes by
    searching."""
    needle = text.strip().lower()
    for _gid, check in boxes:
        check.setVisible(not needle or needle in check.text().lower())


def add_group_checks(
    layout: Any,
    groups: list[tuple[str, str]],
    checked: Any,
    boxes: list[tuple[str, Any]],
) -> None:
    """Tick boxes for ``groups`` in ``layout``: a "Find a group" box and a
    scrolling area once there are many, so hundreds of groups stay usable."""
    ticked = set(checked)
    find = None
    if len(groups) > FIND_AT:
        find = QLineEdit()
        find.setPlaceholderText("Find a group")
        find.setClearButtonEnabled(True)
        layout.addWidget(find)
    holder = QWidget()
    inner = QVBoxLayout(holder)
    inner.setContentsMargins(0, 0, 0, 0)
    for group_id, name in groups:
        check = QCheckBox(name)
        check.setChecked(group_id in ticked)
        inner.addWidget(check)
        boxes.append((group_id, check))
    if len(groups) > SCROLL_AT:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setMinimumHeight(150)
        area.setMaximumHeight(240)
        area.setWidget(holder)
        layout.addWidget(area)
    else:
        layout.addWidget(holder)
    if find is not None:
        find.textChanged.connect(lambda text: filter_boxes(boxes, text))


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


def ask_share_layers(parent: Any, group: str, titles: list[str]) -> bool:
    """Ask before opening layers to a group. "Don't share" is the default
    and what Esc gives."""
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtWidgets import QMessageBox

    from ..publish.group_share import closed_layers_question

    q = closed_layers_question(group, titles)
    box = QMessageBox(parent)
    box.setWindowTitle("GratisGIS")
    box.setIcon(QMessageBox.Icon.NoIcon)
    # Group and layer names are written by other people: never markup.
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(q.heading)
    box.setInformativeText(q.line)
    box.setDetailedText(q.details)
    share = box.addButton(q.share_label, QMessageBox.ButtonRole.AcceptRole)
    skip = box.addButton(q.skip_label, QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(skip)
    box.setEscapeButton(skip)
    box.exec()
    return box.clickedButton() is share
