# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sharing with groups at publish time.

The portal decides who may share with which group, so a refused share
must come back as a note, never undo a publish that worked.
"""
from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any, ClassVar

import pytest

from gratisgis_client.errors import PortalError
from gratisgis_qgis.publish.group_share import (
    ShareQuestion,
    cannot_open_for_access_text,
    cannot_open_sentence,
    cannot_open_text,
    check_failed_text,
    closed_layers_for_groups,
    closed_layers_question,
    layers_closed_to_everyone,
    left_as_they_were_text,
    map_layer_item_ids,
    share_closed_layers,
    share_failure_text,
    share_item_with_groups,
    share_question,
    sharing_check_failed_text,
)
from gratisgis_qgis.tasks import InlineTaskHandle
from tests.plugin.conftest import install_qgis_stub


class _Items:
    def __init__(self, refuse: set[str] | None = None) -> None:
        self.shared: list[tuple[str, str]] = []
        self._refuse = refuse or set()

    def share_with_group(self, item_id: str, group_id: str) -> None:
        if group_id in self._refuse:
            raise RuntimeError("403")
        self.shared.append((item_id, group_id))


class TestShareItemWithGroups:
    def test_shares_with_each_group_once(self) -> None:
        items = _Items()
        failed = share_item_with_groups(
            SimpleNamespace(items=items), "i1", ["g1", "g2", "g1"]
        )
        assert failed == []
        assert items.shared == [("i1", "g1"), ("i1", "g2")]

    def test_refusal_is_returned_and_the_rest_still_go(self) -> None:
        items = _Items(refuse={"g1"})
        failed = share_item_with_groups(
            SimpleNamespace(items=items), "i1", ["g1", "g2"]
        )
        assert failed == ["g1"]
        assert items.shared == [("i1", "g2")]

    def test_no_groups_is_a_no_op(self) -> None:
        items = _Items()
        assert share_item_with_groups(SimpleNamespace(items=items), "i1", None) == []
        assert items.shared == []


class TestShareFailureText:
    def test_empty_when_nothing_failed(self) -> None:
        assert share_failure_text([], {}) == ""

    def test_names_the_groups_and_points_to_sharing(self) -> None:
        text = share_failure_text(["g1", "g9"], {"g1": "Roads crew"})
        assert "Roads crew" in text and "g9" in text
        assert "Sharing..." in text


class _Box:
    def __init__(self, text: str = "") -> None:
        self.text = lambda: text  # type: ignore[assignment]
        self.checked = False
        self.visible = True

    def isChecked(self) -> bool:
        return self.checked

    def setChecked(self, v: bool) -> None:
        self.checked = v

    def setVisible(self, v: bool) -> None:
        self.visible = v

    def deleteLater(self) -> None:
        pass


class _Layout:
    def __init__(self) -> None:
        self.widgets: list[Any] = []

    def setContentsMargins(self, *_a: int) -> None:
        pass

    def addWidget(self, w: Any) -> None:
        self.widgets.append(w)

    def removeWidget(self, w: Any) -> None:
        self.widgets.remove(w)

    def count(self) -> int:
        return len(self.widgets)

    def takeAt(self, _i: int) -> Any:
        w = self.widgets.pop(0)
        return SimpleNamespace(widget=lambda: w)


class _Container:
    def __init__(self) -> None:
        self.visible = False

    def deleteLater(self) -> None:
        pass

    def setVisible(self, v: bool) -> None:
        self.visible = v


class _Signal:
    def __init__(self) -> None:
        self.fns: list[Any] = []

    def connect(self, fn: Any) -> None:
        self.fns.append(fn)


class _Edit:
    instances: ClassVar[list[Any]] = []

    def __init__(self) -> None:
        self.textChanged = _Signal()
        _Edit.instances.append(self)

    def setPlaceholderText(self, _t: str) -> None: ...

    def setClearButtonEnabled(self, _v: bool) -> None: ...


class _Area:
    instances: ClassVar[list[Any]] = []

    def __init__(self) -> None:
        _Area.instances.append(self)

    def setWidgetResizable(self, _v: bool) -> None: ...

    def setMinimumHeight(self, _v: int) -> None: ...

    def setMaximumHeight(self, _v: int) -> None: ...

    def setWidget(self, _w: Any) -> None: ...


@pytest.fixture
def picker(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    install_qgis_stub(
        monkeypatch,
        {
            "qgis.PyQt.QtWidgets": {
                n: type(n, (), {})
                for n in ("QCheckBox", "QLabel", "QLineEdit", "QScrollArea", "QVBoxLayout", "QWidget")
            }
        },
    )
    import gratisgis_qgis.ui.group_picker as m

    # The module may already be imported with other stubs; pin ours.
    monkeypatch.setattr(m, "QCheckBox", _Box)
    monkeypatch.setattr(m, "QLabel", _Box)
    monkeypatch.setattr(m, "QVBoxLayout", lambda _w: _Layout())
    monkeypatch.setattr(m, "QWidget", lambda _p=None: _Container())
    monkeypatch.setattr(m, "QLineEdit", _Edit)
    monkeypatch.setattr(m, "QScrollArea", _Area)
    return m


class TestManyGroups:
    def test_a_few_groups_get_no_search_box_or_scrolling(self, picker: ModuleType) -> None:
        _Edit.instances.clear()
        _Area.instances.clear()
        picker.add_group_checks(_Layout(), [(str(i), f"G{i}") for i in range(3)], (), [])
        assert _Edit.instances == [] and _Area.instances == []

    def test_hundreds_of_groups_get_a_find_box_and_a_scroll_area(self, picker: ModuleType) -> None:
        _Edit.instances.clear()
        _Area.instances.clear()
        boxes: list[tuple[str, Any]] = []
        picker.add_group_checks(
            _Layout(), [(str(i), f"Crew {i}") for i in range(300)], {"7"}, boxes
        )
        assert len(_Edit.instances) == 1 and len(_Area.instances) == 1
        assert [g for g, b in boxes if b.isChecked()] == ["7"]
        _Edit.instances[0].textChanged.fns[0]("crew 29")
        shown = [b.text() for _g, b in boxes if b.visible]
        assert "Crew 29" in shown and "Crew 290" in shown and "Crew 3" not in shown

    def test_searching_keeps_ticks_on_hidden_groups(self, picker: ModuleType) -> None:
        boxes: list[tuple[str, Any]] = []
        picker.add_group_checks(_Layout(), [("a", "Alpha"), ("b", "Beta")], {"a"}, boxes)
        picker.filter_boxes(boxes, "beta")
        assert [b.visible for _g, b in boxes] == [False, True]
        assert picker.chosen_group_ids(boxes) == ["a"]
        picker.filter_boxes(boxes, "  ")
        assert all(b.visible for _g, b in boxes)


class TestGroupPicker:
    def test_fill_shows_a_box_per_group_and_reads_ticks(self, picker: ModuleType) -> None:
        box, layout = _Container(), _Layout()
        boxes: list[tuple[str, Any]] = []
        picker.fill_group_box(box, layout, [("g1", "A"), ("g2", "B")], boxes)
        assert box.visible and [b.text() for _g, b in boxes] == ["A", "B"]
        boxes[1][1].checked = True
        assert picker.chosen_group_ids(boxes) == ["g2"]

    def test_refill_replaces_and_empty_hides(self, picker: ModuleType) -> None:
        box, layout = _Container(), _Layout()
        boxes: list[tuple[str, Any]] = []
        picker.fill_group_box(box, layout, [("g1", "A")], boxes)
        picker.fill_group_box(box, layout, [("g3", "C")], boxes)
        assert [g for g, _b in boxes] == ["g3"]
        picker.fill_group_box(box, layout, [], boxes)
        assert boxes == [] and not box.visible

    def test_make_group_box_starts_hidden(self, picker: ModuleType) -> None:
        box, _layout = picker.make_group_box(None)
        assert not box.visible

    def test_load_groups_sorts_by_name(
        self, picker: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        groups = [
            SimpleNamespace(id="2", name="b"),
            SimpleNamespace(id="1", name="A"),
            SimpleNamespace(id="9", name="not mine"),
        ]
        client = SimpleNamespace(
            groups=SimpleNamespace(list=lambda: groups, my_group_ids=lambda _u: {"1", "2"})
        )
        monkeypatch.setattr(picker, "get_client", lambda _p: client)
        captured: dict[str, Any] = {}

        def fake_run(_d: str, fn: Any, ok: Any, _err: Any, **_kw: Any) -> None:
            ok(fn(InlineTaskHandle()))

        monkeypatch.setattr(picker, "run_in_task", fake_run)
        picker.load_groups(SimpleNamespace(user_id="u1"), lambda g: captured.setdefault("g", g))
        assert captured["g"] == [("1", "A"), ("2", "b")]

    def test_no_user_id_offers_no_groups(
        self, picker: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Any] = []

        def fake_run(_d: str, fn: Any, ok: Any, _err: Any, **_kw: Any) -> None:
            ok(fn(InlineTaskHandle()))

        monkeypatch.setattr(picker, "run_in_task", fake_run)
        picker.load_groups(SimpleNamespace(user_id=""), seen.append)
        assert seen == [[]]

    def test_load_groups_failure_gives_no_groups(
        self, picker: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Any] = []

        def fake_run(_d: str, _fn: Any, _ok: Any, err: Any, **_kw: Any) -> None:
            err(RuntimeError("down"))

        monkeypatch.setattr(picker, "run_in_task", fake_run)
        picker.load_groups(object(), seen.append)
        assert seen == [[]]


class TestRasterPipelineSharesWithGroups:
    def _run(self, monkeypatch: pytest.MonkeyPatch, refuse: set[str]) -> tuple[Any, _Items]:
        install_qgis_stub(
            monkeypatch,
            {
                "qgis.PyQt.QtCore": {
                    "Qt": type("Qt", (), {}),
                    "QTimer": type("QTimer", (), {}),
                    "QSettings": type("QSettings", (), {}),
                },
                "qgis.PyQt.QtWidgets": {
                    n: type(n, (), {})
                    for n in ("QApplication", "QCheckBox", "QScrollArea", "QComboBox", "QDialog",
                              "QDialogButtonBox", "QFileDialog", "QFormLayout",
                              "QHBoxLayout", "QLabel", "QLineEdit", "QListWidget",
                              "QListWidgetItem", "QMessageBox", "QPlainTextEdit",
                              "QProgressBar", "QPushButton", "QTextEdit",
                              "QVBoxLayout", "QWidget")
                },
            },
        )
        import gratisgis_qgis.ui.publish_raster_dialog as mod

        items = _Items(refuse)
        items.create = lambda **kw: SimpleNamespace(id="t1")  # type: ignore[attr-defined]
        items.delete = lambda _i: None  # type: ignore[attr-defined]
        client = SimpleNamespace(items=items, storage=SimpleNamespace(
            check_tile_layer_space=lambda **kw: SimpleNamespace(ok=True, reason=None),
            presign_upload=lambda **kw: (_ for _ in ()).throw(RuntimeError("stop")),
        ))
        monkeypatch.setattr(mod, "get_client", lambda _p: client)
        return mod, items

    def test_group_ids_are_accepted_by_the_pipeline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        mod, items = self._run(monkeypatch, set())
        with pytest.raises(RuntimeError):
            mod.run_raster_pipeline(
                InlineTaskHandle(), profile=None, file_path="x", file_name="x",
                size=1, title="t", description=None, access="private",
                needs_server_conversion=False, cleanup_notes=[], group_ids=["g1"],
            )
        # The failed upload never reaches the share step.
        assert items.shared == []


class _Client:
    def __init__(self, layers: dict[str, tuple[str, str]], shares: dict[str, list[str]], refuse: set[str] | None = None) -> None:
        self.shared: list[tuple[str, str]] = []
        refused = refuse or set()

        def get(i: str) -> Any:
            if i not in layers:
                raise PortalError("not found", status=404)
            title, access = layers[i]
            return SimpleNamespace(title=title, access=access)

        def list_group_shares(i: str) -> list[str]:
            if i not in shares:
                raise PortalError("forbidden", status=403)
            return shares[i]

        def share_with_group(i: str, g: str) -> None:
            if i in refused:
                raise RuntimeError("403")
            self.shared.append((i, g))

        self.items = SimpleNamespace(
            get=get, list_group_shares=list_group_shares, share_with_group=share_with_group
        )


_LAYERS = {
    "a": ("Parcels", "private"),
    "b": ("Roads", "private"),
    "c": ("Open", "org"),
}


class TestClosedLayers:
    def test_only_private_layers_not_shared_with_the_group_are_closed(self) -> None:
        c = _Client(_LAYERS, {"a": ["g1"], "b": []})
        assert closed_layers_for_groups(c, ["a", "b", "c"], ["g1"]) == {"g1": [("b", "Roads")]}
        assert c.shared == []  # a read: nothing is opened up here

    def test_a_layer_the_portal_does_not_answer_for_counts_as_closed(self) -> None:
        c = _Client(_LAYERS, {"b": ["g1"]})
        assert closed_layers_for_groups(c, ["a", "hidden"], ["g1"]) == {
            "g1": [("a", "Parcels"), ("hidden", "a layer you cannot open yourself")]
        }

    def test_no_groups_asks_nothing(self) -> None:
        assert closed_layers_for_groups(_Client(_LAYERS, {}), ["a"], []) == {}


class TestShareClosedLayers:
    def test_shares_and_reports_refusals_by_group(self) -> None:
        c = _Client(_LAYERS, {}, refuse={"b"})
        out = share_closed_layers(c, {"g1": [("a", "Parcels"), ("b", "Roads")]})
        assert c.shared == [("a", "g1")]
        assert out == [("g1", ["Roads"])]


class TestCannotOpenText:
    def test_single_and_plural_wording_match_the_pro_add_in(self) -> None:
        one = cannot_open_text([("g1", ["Roads"])], {"g1": "Crew"})
        assert one == (
            "Not done: People in Crew cannot open this layer the map uses, "
            "so they would see the map without it: Roads."
        )
        assert cannot_open_sentence("Crew", ["Roads"]).startswith("People in Crew")
        assert share_question("Crew", 1) == "Share it with Crew too?"
        assert share_question("Crew", 2) == "Share them with Crew too?"
        many = cannot_open_text([("g1", ["a", "b", "c", "d", "e", "f", "g"])], {"g1": "Crew"})
        assert "these layers the map uses" in many and "a, b, c, d, e and 2 more." in many
        assert cannot_open_text([], {}) == ""


class TestMapOpenedToEveryone:
    def test_org_needs_org_or_public_and_public_needs_public(self) -> None:
        c = _Client({"a": ("Parcels", "private"), "b": ("Roads", "org"), "c": ("Open", "public")}, {})
        assert layers_closed_to_everyone(c, ["a", "b", "c"], "org") == ["Parcels"]
        assert layers_closed_to_everyone(c, ["a", "b", "c"], "public") == ["Parcels", "Roads"]
        assert layers_closed_to_everyone(c, ["a"], "private") == []

    def test_a_layer_the_publisher_cannot_open_reads_as_such(self) -> None:
        c = _Client({}, {})
        assert layers_closed_to_everyone(c, ["x"], "org") == ["a layer you cannot open yourself"]

    def test_wording_matches_pro(self) -> None:
        assert cannot_open_for_access_text("org", ["A"]) == (
            "Not done: Everyone in your organization cannot open this layer the map uses, "
            "so they would see the map without it: A."
        )
        assert cannot_open_for_access_text("public", ["A", "B"]).startswith(
            "Not done: Anyone on the internet cannot open these layers the map uses"
        )
        assert cannot_open_for_access_text("org", []) == ""


class TestPro2516Wording:
    def test_question_singular_and_plural(self) -> None:
        one = closed_layers_question("Crew", ["Roads"])
        assert isinstance(one, ShareQuestion)
        assert one.heading == "Share this layer with Crew?"
        assert one.line == "People in Crew can't open it yet: Roads."
        assert one.details == (
            "If you don't share, it stays as it is and the group sees the map without it."
        )
        assert (one.share_label, one.skip_label) == ("Share layer", "Don't share")
        many = closed_layers_question("Randolph", ["Parks", "Wells"])
        assert many.heading == "Share 2 layers with Randolph?"
        assert many.line == "People in Randolph can't open them yet: Parks, Wells."
        assert many.share_label == "Share layers"
        six = closed_layers_question("Crew", ["a", "b", "c", "d", "e", "f"])
        assert "a, b, c, d, e and 1 more." in six.line
        assert "they stay as they are" in six.details

    def test_no_and_failed_check_lines(self) -> None:
        assert left_as_they_were_text("Crew", ["Roads"]).startswith(
            "Left as they were, as you chose: People in Crew cannot open this layer"
        )
        assert check_failed_text(["Crew"], "offline.") == (
            "Could not check whether Crew can open the layers already on the portal "
            "(offline), so nothing was published."
        )

    def test_a_network_error_is_a_failed_check_not_a_closed_layer(self) -> None:
        c = _Client(_LAYERS, {})
        def boom(_i: str) -> Any:
            raise OSError("network down")
        c.items.get = boom
        with pytest.raises(OSError):
            closed_layers_for_groups(c, ["a"], ["g1"])
        with pytest.raises(OSError):
            layers_closed_to_everyone(c, ["a"], "org")


def test_layers_the_person_cannot_see_read_as_not_done_not_as_chosen() -> None:
    text = cannot_open_text([("g1", ["a layer you cannot open yourself"])], {"g1": "Crew"})
    assert text.startswith("Not done: People in Crew cannot open this layer the map uses")
    assert "as you chose" not in text


class TestAskShareLayers:
    """The Share layers question: plain text, and Don't share is the default."""

    def _run(self, monkeypatch: pytest.MonkeyPatch, click: str) -> tuple[bool, dict[str, Any]]:
        seen: dict[str, Any] = {}

        class _Msg:
            class Icon:
                NoIcon = 0

            class ButtonRole:
                AcceptRole = 0
                RejectRole = 1

            def __init__(self, _parent: Any) -> None:
                self.buttons: dict[str, Any] = {}

            def setWindowTitle(self, t: str) -> None:  # Qt API name
                seen["title"] = t

            def setIcon(self, _i: Any) -> None:  # Qt API name
                pass

            def setTextFormat(self, f: Any) -> None:  # Qt API name
                seen["format"] = f

            def setText(self, t: str) -> None:  # Qt API name
                seen["text"] = t

            def setInformativeText(self, t: str) -> None:  # Qt API name
                seen["line"] = t

            def setDetailedText(self, t: str) -> None:  # Qt API name
                seen["details"] = t

            def addButton(self, label: str, _role: Any) -> Any:  # Qt API name
                self.buttons[label] = object()
                return self.buttons[label]

            def setDefaultButton(self, b: Any) -> None:  # Qt API name
                seen["default"] = b

            def setEscapeButton(self, b: Any) -> None:  # Qt API name
                seen["escape"] = b

            def exec(self) -> None:
                seen["shown"] = True

            def clickedButton(self) -> Any:  # Qt API name
                seen["skip"] = self.buttons["Don't share"]
                return self.buttons[click]

        widgets: dict[str, object] = {
            n: type(n, (), {})
            for n in ("QCheckBox", "QLabel", "QLineEdit", "QScrollArea", "QVBoxLayout", "QWidget")
        }
        widgets["QMessageBox"] = _Msg
        install_qgis_stub(
            monkeypatch,
            {
                "qgis.PyQt.QtWidgets": widgets,
                "qgis.PyQt.QtCore": {"Qt": SimpleNamespace(TextFormat=SimpleNamespace(PlainText=2))},
            },
        )
        import gratisgis_qgis.ui.group_picker as m

        return m.ask_share_layers(None, "Randolph", ["Parks", "Wells"]), seen

    def test_share_layers_says_yes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        answer, seen = self._run(monkeypatch, "Share layers")
        assert answer is True
        assert seen["text"] == "Share 2 layers with Randolph?" and seen["format"] == 2
        assert seen["default"] is seen["skip"] and seen["escape"] is seen["skip"]

    def test_dont_share_says_no(self, monkeypatch: pytest.MonkeyPatch) -> None:
        answer, _seen = self._run(monkeypatch, "Don't share")
        assert answer is False


class TestMapLayerHelpers:
    def test_layer_item_ids_come_from_the_layer_sources(self) -> None:
        data = {"layers": [{"source": {"itemId": "a"}}, {"source": {"url": "x"}}, {"source": {"itemId": "b"}}]}
        assert map_layer_item_ids(data) == ["a", "b"]
        assert map_layer_item_ids(None) == [] and map_layer_item_ids({"layers": 3}) == []

    def test_sharing_check_failed_text(self) -> None:
        assert sharing_check_failed_text(["Crew"], "offline.") == (
            "Could not check whether Crew can open the layers of this map (offline), "
            "so nothing was changed."
        )
