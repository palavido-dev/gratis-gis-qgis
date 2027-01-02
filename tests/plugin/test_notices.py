# SPDX-License-Identifier: AGPL-3.0-or-later
"""Result wording shared by publish and open, as the Pro add-in words it."""
from __future__ import annotations

from types import SimpleNamespace

from gratisgis_qgis.notices import (
    not_opened_line,
    opened_problem_heading,
    opened_text,
    opened_title,
    published_text,
    published_title,
    show_notice,
)


def test_published_words() -> None:
    assert published_title() == "Published"
    assert published_text("Water network") == '"Water network" is on the portal.'


def test_opened_words() -> None:
    assert opened_title("Water network") == 'Opened "Water network"'
    assert opened_text(4) == "4 layers. Styling and other portal settings stay in the portal."
    assert opened_text(1).startswith("1 layer. ")
    assert not_opened_line(1) == "1 layer was not opened."
    assert not_opened_line(2) == "2 layers were not opened."
    assert opened_problem_heading("W", 3) == 'Opened "W" with 3 layers'


def test_a_notice_goes_to_the_message_bar_and_never_fails_without_one() -> None:
    seen: list[tuple[str, str]] = []
    bar = SimpleNamespace(pushSuccess=lambda t, x: seen.append((t, x)))
    show_notice(SimpleNamespace(messageBar=lambda: bar), "Published", "x")
    assert seen == [("Published", "x")]
    show_notice(None, "a", "b")
