# SPDX-License-Identifier: AGPL-3.0-or-later
"""Result wording shared by the publish and open flows.

A quiet notice in the QGIS message bar when everything went through, and
a small window only when something needs a look. Words follow the
ArcGIS Pro add-in.
"""
from __future__ import annotations

from typing import Any


def _layers(n: int) -> str:
    return f"{n} layer" if n == 1 else f"{n} layers"


def published_title() -> str:
    return "Published"


def published_text(title: str) -> str:
    return f'"{title}" is on the portal.'


def opened_title(title: str) -> str:
    return f'Opened "{title}"'


def opened_text(added: int) -> str:
    return f"{_layers(added)}. Styling and other portal settings stay in the portal."


def not_opened_line(problems: int) -> str:
    return "1 layer was not opened." if problems == 1 else f"{problems} layers were not opened."


def opened_problem_heading(title: str, added: int) -> str:
    return f'Opened "{title}" with {_layers(added)}'


def show_notice(iface: Any, title: str, text: str) -> None:
    """A success notice in the message bar (nothing when there is no QGIS window)."""
    if iface is not None:
        iface.messageBar().pushSuccess(title, text)


def looks_line(needing: int, total: int) -> str:
    """The Publish report's line about symbols, labels and pop-ups."""
    if needing == 0:
        return f"All {_layers(total)} came across as they are."
    need = "needs" if needing == 1 else "need"
    return f"Symbols, labels and pop-ups: {needing} of {_layers(total)} {need} a look."


def report_text(heading: str, lines: list[str]) -> str:
    """Plain text of a Publish report, for Save report."""
    return "\n\n".join([heading, *[line for line in lines if line]]) + "\n"
