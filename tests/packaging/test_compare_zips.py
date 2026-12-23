# SPDX-License-Identifier: AGPL-3.0-or-later
"""compare_zips: same content passes whatever the timestamps, changes fail."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))

import compare_zips as cz


def _make(path: Path, files: dict[str, str], date: tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0)) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(zipfile.ZipInfo(name, date), text)
    return path


def test_same_content_different_dates(tmp_path: Path) -> None:
    a = _make(tmp_path / "a.zip", {"p/x.py": "1"}, (2026, 1, 1, 0, 0, 0))
    b = _make(tmp_path / "b.zip", {"p/x.py": "1"}, (2026, 6, 6, 6, 6, 6))
    assert cz.differences(a, b) == []
    assert cz.main([str(a), str(b)]) == 0


def test_changed_extra_and_missing_files_fail(tmp_path: Path) -> None:
    a = _make(tmp_path / "a.zip", {"p/x.py": "1", "p/y.py": "2"})
    b = _make(tmp_path / "b.zip", {"p/x.py": "changed", "p/z.py": "3"})
    diff = cz.differences(a, b)
    assert "different content: p/x.py" in diff
    assert "only in a.zip: p/y.py" in diff
    assert "only in b.zip: p/z.py" in diff
    assert cz.main([str(a), str(b)]) == 1
