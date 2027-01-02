# SPDX-License-Identifier: AGPL-3.0-or-later
"""The "What uses this" window.

A heading, the type, one summary line, one highlighted line only when
something needs attention, then the items grouped by kind. Layout and
words follow the ArcGIS Pro add-in.
"""
from __future__ import annotations

from html import escape
from typing import Any

from qgis.PyQt.QtCore import Qt  # type: ignore[import-not-found]
from qgis.PyQt.QtWidgets import (  # type: ignore[import-not-found]
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..usage import (
    NOT_LISTED_NOTE,
    Usage,
    grouped_rows,
    item_page_url,
    row_detail,
    summary_line,
    type_heading,
    warning_line,
)

_MUTED = "color: gray;"
_WARNING = (
    "background-color: rgba(245, 166, 35, 45); border-radius: 4px; padding: 6px 8px;"
)


def _label(text: str, style: str = "", rich: bool = False) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    # Titles are written by other people: plain text unless it is our own link.
    label.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    if rich:
        label.setOpenExternalLinks(True)
    if style:
        label.setStyleSheet(style)
    return label


class UsageDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        item_type: str,
        usage: Usage,
        portal_url: str,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("What uses this")
        self.setMinimumWidth(460)
        self.setMinimumHeight(260)
        root = QVBoxLayout(self)

        heading = _label(title, "font-size: 14pt; font-weight: bold;")
        root.addWidget(heading)
        root.addWidget(_label(type_heading(item_type), _MUTED))

        if summary := summary_line(usage):
            root.addWidget(_label(summary))
        if warning := warning_line(usage):
            root.addWidget(_label(warning, _WARNING))

        groups = grouped_rows(usage)
        if groups:
            root.addWidget(self._list(groups, portal_url), 1)
        else:
            root.addStretch(1)

        bottom = QHBoxLayout()
        bottom.addWidget(_label(NOT_LISTED_NOTE, _MUTED), 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        root.addLayout(bottom)

    @staticmethod
    def _list(groups: list[tuple[str, list[dict[str, Any]]]], portal_url: str) -> QWidget:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 4, 0, 0)
        for heading, rows in groups:
            column.addWidget(_label(f"{heading} ({len(rows)})", "font-weight: bold;"))
            for row in rows:
                line = QHBoxLayout()
                text = QVBoxLayout()
                text.setSpacing(0)
                name = str(row.get("title") or row.get("id") or "")
                text.addWidget(_label(name))
                if detail := row_detail(row):
                    text.addWidget(_label(detail, _MUTED))
                line.addLayout(text, 1)
                url = item_page_url(portal_url, str(row.get("id") or ""))
                line.addWidget(
                    _label(f'<a href="{escape(url, quote=True)}">Open in portal</a>', rich=True)
                )
                column.addLayout(line)
        column.addStretch(1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(holder)
        return area
