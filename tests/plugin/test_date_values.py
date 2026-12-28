# SPDX-License-Identifier: AGPL-3.0-or-later
"""Date and time attributes go to the portal as ISO 8601.

The defect: a clone row with a filled date field (QDateTime) was sent
as the object's Python repr, "PyQt6.QtCore.QDateTime(2026, 12, 6, ...)",
and the portal rejected the whole update with HTTP 400. Because an
update sends every attribute, any edit to such a row failed, even one
that only touched a text field.

Pinned here: sent values are ISO text for Qt and Python dates, times and
datetimes; invalid (null) Qt dates go out as null; and the attribute
hash stays exactly as before, so existing clones' baselines don't
suddenly read every dated row as edited.
"""
from __future__ import annotations

import datetime
import hashlib
import json
from types import ModuleType

import pytest

from gratisgis_qgis.offline.sync_state import (
    _user_properties,
    hash_attributes,
    sendable_value,
    temporal_iso,
)
from tests.plugin.conftest import install_qgis_stub

UTC = datetime.timezone.utc
PDT = datetime.timezone(datetime.timedelta(hours=-7))
WHEN = datetime.datetime(2026, 12, 6, 6, 42, 12, 51000, tzinfo=UTC)


class FakeQt:
    """The two Qt enums the conversion uses."""

    class DateFormat:
        ISODateWithMs = "ISODateWithMs"

    class TimeSpec:
        LocalTime = 0
        UTC = 1
        OffsetFromUTC = 2


class FakeQDateTime:
    """Stands in for PyQt's QDateTime, including its pitfalls.

    Like real PyQt, ``toPyDateTime()`` drops the zone, and
    ``toString(ISODateWithMs)`` writes local time with no offset. The
    stored value is an aware datetime; ``spec`` says how Qt holds it.
    """

    def __init__(self, value: datetime.datetime | None, spec: int = FakeQt.TimeSpec.UTC) -> None:
        self._value = value
        self._spec = spec

    def isValid(self) -> bool:
        return self._value is not None

    def timeSpec(self) -> int:
        return self._spec

    def offsetFromUtc(self) -> int:
        assert self._value is not None
        offset = self._value.utcoffset()
        assert offset is not None
        return int(offset.total_seconds())

    def toOffsetFromUtc(self, seconds: int) -> FakeQDateTime:
        assert self._value is not None
        zone = datetime.timezone(datetime.timedelta(seconds=seconds))
        return FakeQDateTime(self._value.astimezone(zone), FakeQt.TimeSpec.OffsetFromUTC)

    def toPyDateTime(self) -> datetime.datetime:
        assert self._value is not None
        return self._value.replace(tzinfo=None)

    def toString(self, fmt: str) -> str:
        assert fmt == FakeQt.DateFormat.ISODateWithMs
        assert self._value is not None
        text = self._value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{self._value.microsecond // 1000:03d}"
        if self._spec == FakeQt.TimeSpec.LocalTime:
            return text
        if self._spec == FakeQt.TimeSpec.UTC:
            return text + "Z"
        return text + self._value.strftime("%z")[:3] + ":" + self._value.strftime("%z")[3:]

    def __repr__(self) -> str:
        return "PyQt6.QtCore.QDateTime(2026, 12, 6, 6, 42, 12, 51, PyQt6.QtCore.Qt.TimeSpec(1))"


class FakeQDate:
    def isValid(self) -> bool:
        return True

    def toPyDate(self) -> datetime.date:
        return datetime.date(2026, 12, 6)


class FakeQTime:
    def isValid(self) -> bool:
        return True

    def toPyTime(self) -> datetime.time:
        return datetime.time(6, 42, 12)


@pytest.fixture(autouse=True)
def qt_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    install_qgis_stub(monkeypatch, {"qgis.PyQt.QtCore": {"Qt": FakeQt}})


class TestSentValues:
    def test_qdatetime_goes_out_as_iso_not_repr(self) -> None:
        sent = _user_properties({"submitted_at": FakeQDateTime(WHEN), "note": "nah"})
        assert sent["submitted_at"] == "2026-12-06T06:42:12.051Z"
        assert "QDateTime" not in json.dumps(sent)
        assert sent["note"] == "nah"

    def test_utc_keeps_its_zone(self) -> None:
        assert sendable_value(FakeQDateTime(WHEN, FakeQt.TimeSpec.UTC)) == "2026-12-06T06:42:12.051Z"

    def test_offset_keeps_its_offset(self) -> None:
        value = FakeQDateTime(WHEN.astimezone(PDT), FakeQt.TimeSpec.OffsetFromUTC)
        assert sendable_value(value) == "2026-12-05T23:42:12.051-07:00"

    def test_local_time_gets_an_explicit_offset(self) -> None:
        # Qt writes local time with no offset; the plugin must add one.
        value = FakeQDateTime(WHEN.astimezone(PDT), FakeQt.TimeSpec.LocalTime)
        assert value.toString(FakeQt.DateFormat.ISODateWithMs) == "2026-12-05T23:42:12.051"
        assert sendable_value(value) == "2026-12-05T23:42:12.051-07:00"

    def test_qdate_and_qtime(self) -> None:
        assert sendable_value(FakeQDate()) == "2026-12-06"
        assert sendable_value(FakeQTime()) == "06:42:12"

    def test_invalid_qdatetime_is_null(self) -> None:
        assert sendable_value(FakeQDateTime(None)) is None

    def test_python_dates_too(self) -> None:
        assert sendable_value(WHEN) == WHEN.isoformat()
        assert sendable_value(datetime.date(2026, 1, 2)) == "2026-01-02"

    def test_python_datetime_without_zone_is_read_as_local(self) -> None:
        naive = datetime.datetime(2026, 12, 6, 6, 42, 12)
        sent = sendable_value(naive)
        assert sent == naive.astimezone().isoformat()
        assert datetime.datetime.fromisoformat(sent).tzinfo is not None

    def test_other_values_unchanged(self) -> None:
        assert sendable_value(3) == 3
        assert sendable_value("x") == "x"
        assert sendable_value(None) is None
        assert temporal_iso("2026-12-06") == (False, None)


class TestHashUnchanged:
    def test_attribute_hash_still_uses_the_old_representation(self) -> None:
        # Baselines in existing clones were hashed with str(QDateTime). If
        # the hash changed, every dated row would read as edited after an
        # upgrade and be re-sent on the next sync.
        value = FakeQDateTime(WHEN)
        old = json.dumps({"d": str(value)}, sort_keys=True, separators=(",", ":"))
        expected = hashlib.sha256(old.encode("utf-8")).hexdigest()[:32]
        assert hash_attributes({"d": value}) == expected


@pytest.fixture
def dialog_mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    widgets = [
        "QComboBox", "QDialog", "QDialogButtonBox", "QFormLayout", "QLabel",
        "QListWidget", "QListWidgetItem", "QMessageBox", "QVBoxLayout", "QWidget",
    ]
    install_qgis_stub(
        monkeypatch,
        {
            "qgis.core": {
                "QgsFeature": type("QgsFeature", (), {}),
                "QgsProject": type("QgsProject", (), {}),
                "QgsVectorLayer": type("QgsVectorLayer", (), {}),
            },
            "qgis.PyQt.QtCore": {
                "Qt": FakeQt,
                "QSettings": type("QSettings", (), {}),
            },
            "qgis.PyQt.QtWidgets": {name: type(name, (), {}) for name in widgets},
        },
    )
    import gratisgis_qgis.ui.push_edits_dialog as mod

    return mod


class TestEditBufferPath:
    def test_coerce_attr_value_converts_dates(self, dialog_mod: ModuleType) -> None:
        assert dialog_mod._coerce_attr_value(FakeQDateTime(WHEN)) == "2026-12-06T06:42:12.051Z"
        assert dialog_mod._coerce_attr_value(FakeQDateTime(None)) is None
        assert dialog_mod._coerce_attr_value(5) == 5
        assert dialog_mod._coerce_attr_value(None) is None
