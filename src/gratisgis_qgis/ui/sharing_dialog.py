# SPDX-License-Identifier: AGPL-3.0-or-later
"""Change who can see a portal item, from the Browser tree (#13).

Every publish ends with the same question, and until now answering it
meant opening the web portal. The dialog is three choices and a save;
the portal enforces who may change what, so the plugin's job is to
present the choice honestly and translate a refusal into a sentence.

The decision logic is pure and tested; the dialog carries it out.
"""
from __future__ import annotations

from typing import Any

from qgis.PyQt.QtCore import Qt  # type: ignore[import-not-found]
from qgis.PyQt.QtWidgets import (  # type: ignore[import-not-found]
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..browser.refresh import refresh_browser_tree
from ..log import get_logger
from ..portal import get_client
from ..publish.group_share import (
    CANNOT_SEE,
    cannot_open_for_access_text,
    cannot_open_text,
    closed_layers_for_groups,
    layers_closed_to_everyone,
    map_layer_item_ids,
    share_closed_layers,
    sharing_check_failed_text,
)
from ..settings import ConnectionProfile
from ..tasks import format_error, run_in_task
from .group_picker import ask_share_layers

_log = get_logger(__name__)

#: (portal value, label, what it means), in the order shown. Plain
#: words, no jargon: the audience is someone deciding who sees their
#: work, not someone who knows what an ACL is.
SHARING_CHOICES: tuple[tuple[str, str, str], ...] = (
    ("private", "Private", "Only you and people you share with"),
    ("org", "Your organization", "Everyone with a login in your organization"),
    ("public", "Public", "Anyone on the internet"),
)

#: The portal's words for a group's permission on an item.
PERMISSION_WORDS = {"view": "Can view", "edit": "Can edit data", "admin": "Can manage"}

#: Most matches listed under "Add a group".
MATCH_LIMIT = 6


def plan_sharing_change(current: str, chosen: str) -> str | None:
    """The access value to save, or None when nothing needs saving.

    None for the no-change case matters: a PATCH that rewrites the
    same value still bumps the item's updated stamp and reorders
    everyone's recency lists, which is a visible side effect of doing
    nothing.
    """
    valid = {value for value, _label, _desc in SHARING_CHOICES}
    if chosen not in valid:
        return None
    if chosen == current:
        return None
    return chosen


def plan_group_share_changes(
    current: list[str], chosen: list[str], available: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """(groups to share with, groups to unshare), both sorted.

    A diff rather than a rewrite: only the boxes the user actually
    changed turn into portal calls, so an untouched group's share row
    (and any geographic limit an admin put on it) is never churned.

    ``available`` are the groups that have a box in the dialog. A share
    with a group that has no box (one this person cannot see, or any
    group when the group list did not load) was never shown as ticked,
    so leaving it unticked is not a choice to remove it: it is kept.
    ``None`` means every group had a box.
    """
    current_set = set(current)
    chosen_set = set(chosen)
    if available is not None:
        current_set &= set(available)
    return (
        sorted(chosen_set - current_set),
        sorted(current_set - chosen_set),
    )


def sharing_error_text(exc: BaseException) -> str:
    """A refusal as a sentence about the situation, not the wire.

    403 is the one worth translating: it means the portal knows this
    item and this user, and the user is not allowed to reshare it.
    Everything else keeps the transport's wording via format_error.
    """
    text = format_error(exc)
    if "403" in text or "Forbidden" in text:
        return (
            "Only the item's owner (or an administrator) can change "
            "who sees it."
        )
    return text


class GroupShareModel:
    """Which groups an item is shared with, and what Save would change.

    Only groups the person can see (``available``) are ever shown or
    changed. A share with any other group is left alone and only
    counted, so hundreds of groups never need hundreds of rows.
    """

    def __init__(self, available: list[tuple[str, str]], shared: dict[str, str]) -> None:
        self._names = dict(available)
        self._initial = {g: p for g, p in shared.items() if g in self._names}
        self.other_count = len([g for g in shared if g not in self._names])
        # group id -> stored permission, or None for one added here
        self._present: dict[str, str | None] = dict(self._initial)

    def rows(self) -> list[tuple[str, str, str]]:
        """(id, name, permission text) of the groups with access, by name."""
        out = []
        for gid, perm in self._present.items():
            word = PERMISSION_WORDS.get(perm or "view", "Can view")
            text = word + (" (not saved yet)" if perm is None else "")
            out.append((gid, self._names[gid], text))
        return sorted(out, key=lambda r: r[1].lower())

    def name_of(self, group_id: str) -> str:
        return self._names.get(group_id, group_id)

    def add(self, group_id: str) -> None:
        if group_id in self._names and group_id not in self._present:
            # A group that had access before and was removed comes back as it was.
            self._present[group_id] = self._initial.get(group_id)

    def remove(self, group_id: str) -> None:
        self._present.pop(group_id, None)

    def matches(self, text: str, limit: int = MATCH_LIMIT) -> tuple[list[tuple[str, str]], int]:
        """Groups to offer under "Add a group" and how many more there are.

        Nothing is listed before typing unless the whole list is short."""
        needle = text.strip().lower()
        pool = sorted(
            ((g, n) for g, n in self._names.items() if g not in self._present),
            key=lambda p: p[1].lower(),
        )
        if needle:
            pool = [p for p in pool if needle in p[1].lower()]
        elif len(pool) > limit:
            return [], 0
        return pool[:limit], max(0, len(pool) - limit)

    def changes(self) -> tuple[list[str], list[str]]:
        """(groups to share with, groups to unshare)."""
        return plan_group_share_changes(
            list(self._initial), list(self._present), list(self._names)
        )

    @property
    def dirty(self) -> bool:
        share, unshare = self.changes()
        return bool(share or unshare)


class _FindBox(QLineEdit):
    """Search box that hands the Down arrow to the match list."""

    def keyPressEvent(self, event: Any) -> None:  # Qt override
        if event.key() == Qt.Key.Key_Down and self.on_down is not None:
            self.on_down()
            return
        super().keyPressEvent(event)

    on_down: Any = None


class _MatchList(QListWidget):
    """Match list where Enter adds the highlighted group."""

    on_enter: Any = None

    def keyPressEvent(self, event: Any) -> None:  # Qt override
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.on_enter is not None:
            self.on_enter(self.currentRow())
            return
        super().keyPressEvent(event)


def _plain(text: str = "", style: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        label.setStyleSheet(style)
    return label


_MUTED = "color: gray;"


class SharingDialog(QDialog):
    """Who can see it, the groups that have access, and a search to add more."""

    def __init__(
        self,
        profile: ConnectionProfile,
        item_id: str,
        item_title: str,
        current_access: str,
        parent: QWidget | None = None,
        *,
        groups: list[tuple[str, str]] | None = None,
        shared_groups: dict[str, str] | None = None,
        item_type: str = "",
    ) -> None:
        super().__init__(parent)
        self._item_type = (item_type or "").replace("-", "_")
        self._closed = False
        self._working = False
        self._profile = profile
        self._item_id = item_id
        self._current = current_access
        self._groups = GroupShareModel(groups or [], shared_groups or {})
        self._has_groups = bool(groups)
        self._match_ids: list[str] = []
        self.setWindowTitle("Sharing")
        self.setMinimumWidth(560)

        inner = QWidget()
        body = QVBoxLayout(inner)
        body.addWidget(_plain(item_title, "font-size: 14pt; font-weight: bold;"))
        body.addWidget(_plain("Who can see it", _MUTED))
        self._radios: list[tuple[str, QRadioButton]] = []
        for value, label, description in SHARING_CHOICES:
            radio = QRadioButton(f"{label}: {description[0].lower()}{description[1:]}")
            radio.setChecked(value == current_access)
            body.addWidget(radio)
            self._radios.append((value, radio))

        self._rows = QVBoxLayout()
        self._find = _FindBox()
        self._matches = _MatchList()
        self._more = _plain("", _MUTED)
        self._other = _plain("", _MUTED)
        if self._has_groups:
            body.addWidget(_plain("Groups", _MUTED))
            body.addLayout(self._rows)
            body.addWidget(_plain("Add a group", _MUTED))
            self._find.setPlaceholderText("Find a group")
            self._find.setClearButtonEnabled(True)
            self._find.textChanged.connect(lambda _t: self._show_matches())
            self._find.returnPressed.connect(self._add_first_match)
            self._find.on_down = self._matches.setFocus
            # One signal for the mouse, one for Enter: a click that also
            # "activates" must not add twice.
            self._matches.itemClicked.connect(lambda item: self._add_match(self._matches.row(item)))
            self._matches.on_enter = self._add_match
            body.addWidget(self._find)
            body.addWidget(self._matches)
            body.addWidget(self._more)
            body.addWidget(self._other)
        body.addStretch(1)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(inner)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Close
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        self._buttons = buttons
        # Enter in the search box or the match list adds a group; it must
        # never press Save.
        for kind in (QDialogButtonBox.StandardButton.Save, QDialogButtonBox.StandardButton.Close):
            button = buttons.button(kind)
            button.setAutoDefault(False)
            button.setDefault(False)

        # The buttons sit outside the scrolling part so they never scroll away.
        root = QVBoxLayout(self)
        root.addWidget(area, 1)
        root.addWidget(buttons)
        self.resize(580, 560 if self._has_groups else 300)
        if self._has_groups:
            self._render()

    # ----- Groups -----

    def _render(self) -> None:
        while self._rows.count():
            item = self._rows.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        rows = self._groups.rows()
        if not rows:
            self._rows.addWidget(_plain("No groups yet", _MUTED))
        for gid, name, text in rows:
            line = QWidget()
            box = QHBoxLayout(line)
            box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(_plain(name), 1)
            box.addWidget(_plain(text, _MUTED))
            remove = QPushButton("Remove")
            remove.setFlat(True)
            remove.setCursor(Qt.CursorShape.PointingHandCursor)
            remove.setStyleSheet("color: palette(link); text-decoration: underline;")
            remove.clicked.connect(lambda _c=False, g=gid: self._remove(g))
            box.addWidget(remove)
            self._rows.addWidget(line)
        if self._groups.other_count:
            n = self._groups.other_count
            word = "group" if n == 1 else "groups"
            self._other.setText(
                f"Also shared with {n} other {word} you are not in. They are not changed here."
            )
        self._show_matches()

    def _show_matches(self) -> None:
        text = self._find.text()
        found, more = self._groups.matches(text)
        self._match_ids = [g for g, _n in found]
        self._matches.clear()
        for _g, name in found:
            self._matches.addItem(name)
        self._matches.setVisible(bool(found))
        # Just tall enough for the rows, so the list never leaves a gap.
        self._matches.setFixedHeight(len(found) * 24 + 8)
        if more:
            self._more.setText(f"{more} more. Keep typing to narrow the list.")
        elif text.strip() and not found:
            self._more.setText("No group by that name.")
        else:
            self._more.setText("")

    def _add_match(self, row: int) -> None:
        if 0 <= row < len(self._match_ids):
            self._groups.add(self._match_ids[row])
            self._find.setText("")
            self._render()

    def _add_first_match(self) -> None:
        self._add_match(0)

    def _remove(self, group_id: str) -> None:
        self._groups.remove(group_id)
        self._render()

    # ----- Save and close -----

    def _chosen(self) -> str:
        for value, radio in self._radios:
            if radio.isChecked():
                return value
        return self._current

    def _dirty(self) -> bool:
        return plan_sharing_change(self._current, self._chosen()) is not None or self._groups.dirty

    def reject(self) -> None:  # Qt override
        if self._dirty() and not _confirm_close(self):
            return
        super().reject()

    def done(self, result: int) -> None:  # QGIS API name
        self._closed = True
        super().done(result)

    def _work(self, on: bool) -> None:
        """Nothing is changed while a check or a save is running."""
        self._working = on
        self._buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(not on)
        self._find.setEnabled(not on)

    def _on_save(self) -> None:
        if self._working:
            return
        access = plan_sharing_change(self._current, self._chosen())
        to_share, to_unshare = self._groups.changes()
        if access is None and not to_share and not to_unshare:
            self.accept()
            return
        if self._item_type == "map" and to_share:
            self._work(True)
            self._check_map_layers(access, to_share, to_unshare)
        else:
            self._write(access, to_share, to_unshare, {}, [])

    def _check_map_layers(
        self, access: str | None, to_share: list[str], to_unshare: list[str]
    ) -> None:
        """Before a map is opened to a group, see which of its layers the
        group cannot open and ask, group by group (Pro does the same)."""

        def check(_handle: Any) -> dict[str, list[tuple[str, str]]]:
            client = get_client(self._profile)
            data = client.items.get_raw(self._item_id).get("data")
            return closed_layers_for_groups(client, map_layer_item_ids(data), to_share)

        def asked(closed: dict[str, list[tuple[str, str]]]) -> None:
            if self._closed:
                return
            chosen: dict[str, list[tuple[str, str]]] = {}
            cannot_see: list[tuple[str, list[str]]] = []
            for group in to_share:
                layers = closed.get(group, [])
                askable = [(i, t) for i, t in layers if t != CANNOT_SEE]
                if askable and ask_share_layers(
                    self, self._groups.name_of(group), [t for _i, t in askable]
                ):
                    chosen[group] = askable
                if len(askable) != len(layers):
                    cannot_see.append((group, [CANNOT_SEE]))
            self._write(access, to_share, to_unshare, chosen, cannot_see)

        def failed(exc: BaseException) -> None:
            _log.error("map layer check failed", exc_info=exc)
            if self._closed:
                return
            self._work(False)
            QMessageBox.warning(
                self,
                "Not saved",
                sharing_check_failed_text(
                    [self._groups.name_of(g) for g in to_share], format_error(exc)
                ),
            )

        run_in_task("GratisGIS: check layer sharing", check, asked, failed, cancelable=False)

    def _write(
        self,
        access: str | None,
        to_share: list[str],
        to_unshare: list[str],
        chosen: dict[str, list[tuple[str, str]]],
        cannot_see: list[tuple[str, list[str]]],
    ) -> None:
        self._work(True)
        notes: list[str] = []
        names = {g: self._groups.name_of(g) for g in [*to_share, *to_unshare]}
        if cannot_see:
            notes.append(cannot_open_text(cannot_see, names))

        def save(_handle: Any) -> None:
            client = get_client(self._profile)
            if access is not None:
                client.items.update(self._item_id, access=access)
            for group_id in to_share:
                client.items.share_with_group(self._item_id, group_id)
            for group_id in to_unshare:
                client.items.unshare_with_group(self._item_id, group_id)
            for group, titles in share_closed_layers(client, chosen):
                notes.append(
                    f"Not done: could not share with {names.get(group, group)}: "
                    + ", ".join(titles) + "."
                )
            if access in ("org", "public") and self._item_type == "map":
                # Opening the map to more people: say which of its layers
                # those people still cannot open.
                try:
                    data = client.items.get_raw(self._item_id).get("data")
                    bad = layers_closed_to_everyone(client, map_layer_item_ids(data), access)
                    notes.append(cannot_open_for_access_text(access, bad))
                except Exception as exc:
                    notes.append(
                        f"Not done: could not check the layers of the map: {format_error(exc)}"
                    )

        def done(_result: Any) -> None:
            # The item may have moved between buckets (My Content
            # stays, but Public and Org listings change), so the tree
            # is refreshed rather than patched in place.
            refresh_browser_tree()
            if self._closed:
                return
            if notes:
                QMessageBox.warning(self, "Sharing", "\n".join(n for n in notes if n))
            self.accept()

        def failed(exc: BaseException) -> None:
            _log.error("sharing change failed", exc_info=exc)
            if self._closed:
                return
            self._work(False)
            QMessageBox.warning(
                self, "Could not change sharing", sharing_error_text(exc)
            )

        run_in_task(
            "GratisGIS: change sharing", save, done, failed, cancelable=False
        )


def _confirm_close(parent: Any) -> bool:
    """Ask before closing with unsaved changes. Keep editing is the default."""
    box = QMessageBox(parent)
    box.setWindowTitle("GratisGIS")
    box.setIcon(QMessageBox.Icon.NoIcon)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText("Close without saving?")
    box.setInformativeText("You changed who this is shared with.")
    close = box.addButton("Close without saving", QMessageBox.ButtonRole.DestructiveRole)
    keep = box.addButton("Keep editing", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(keep)
    box.setEscapeButton(keep)
    box.exec()
    return box.clickedButton() is close
