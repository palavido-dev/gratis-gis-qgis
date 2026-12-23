# SPDX-License-Identifier: AGPL-3.0-or-later
"""The catalog upload script: zip checks, skip rules, and token hygiene.

Nothing here touches the network; the two catalog calls are replaced.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))

import upload_to_catalog as up

TOKEN = "s3cret-token-value"


def _zip(tmp_path: Path, version: str = "1.2.3", top: str = "gratisgis_qgis") -> Path:
    path = tmp_path / "plugin.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"{top}/metadata.txt", f"[general]\nname=X\nversion={version}\n")
        zf.writestr(f"{top}/__init__.py", "")
    return path


def test_valid_zip_passes(tmp_path: Path) -> None:
    up.check_zip(_zip(tmp_path), "1.2.3")


def test_version_mismatch_fails(tmp_path: Path) -> None:
    with pytest.raises(up.CatalogError, match=r"1\.2\.3 but the release is 1\.2\.4"):
        up.check_zip(_zip(tmp_path), "1.2.4")


def test_wrong_folder_fails(tmp_path: Path) -> None:
    with pytest.raises(up.CatalogError, match="one top-level folder"):
        up.check_zip(_zip(tmp_path, top="other"), "1.2.3")


def test_two_folders_fail(tmp_path: Path) -> None:
    path = _zip(tmp_path)
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("extra/file.txt", "x")
    with pytest.raises(up.CatalogError, match="one top-level folder"):
        up.check_zip(path, "1.2.3")


def test_missing_init_fails(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("gratisgis_qgis/metadata.txt", "version=1.2.3\n")
    with pytest.raises(up.CatalogError, match=r"__init__\.py"):
        up.check_zip(path, "1.2.3")


def _patch(monkeypatch: pytest.MonkeyPatch, exists: bool, calls: list[str]) -> None:
    monkeypatch.setattr(up, "version_exists", lambda *a: exists)

    def fake_upload(*a: Any) -> dict[str, Any]:
        calls.append("upload")
        return {"message": "saved", "validation_status": "validating"}

    monkeypatch.setattr(up, "upload", fake_upload)


def test_already_published_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    _patch(monkeypatch, True, calls)
    monkeypatch.setenv(up.TOKEN_ENV, TOKEN)
    assert up.run([str(_zip(tmp_path)), "--version", "1.2.3"]) == 0
    assert calls == []


def test_dry_run_never_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    _patch(monkeypatch, False, calls)
    monkeypatch.setenv(up.TOKEN_ENV, TOKEN)
    assert up.run([str(_zip(tmp_path)), "--version", "1.2.3", "--dry-run"]) == 0
    assert calls == []


def test_no_token_warns_and_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []
    _patch(monkeypatch, False, calls)
    monkeypatch.delenv(up.TOKEN_ENV, raising=False)
    assert up.run([str(_zip(tmp_path)), "--version", "1.2.3"]) == 0
    assert calls == []
    assert "NOT uploaded" in capsys.readouterr().out


def test_upload_happens_with_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []
    _patch(monkeypatch, False, calls)
    monkeypatch.setenv(up.TOKEN_ENV, TOKEN)
    assert up.run([str(_zip(tmp_path)), "--version", "1.2.3"]) == 0
    assert calls == ["upload"]
    assert TOKEN not in capsys.readouterr().out


def test_rejection_fails_and_hides_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(up, "version_exists", lambda *a: False)

    def boom(*a: Any) -> dict[str, Any]:
        raise up.CatalogError(f"catalog rejected the upload: HTTP 400 echo {TOKEN}")

    monkeypatch.setattr(up, "upload", boom)
    monkeypatch.setenv(up.TOKEN_ENV, TOKEN)
    assert up.run([str(_zip(tmp_path)), "--version", "1.2.3"]) == 1
    out = capsys.readouterr().out
    assert "rejected" in out
    assert TOKEN not in out


def test_pending_duplicate_counts_as_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(up, "version_exists", lambda *a: False)

    def dup(*a: Any) -> dict[str, Any]:
        raise up.CatalogError(
            "HTTP 400 A plugin with this name (X) and version number (1.2.3) already exists."
        )

    monkeypatch.setattr(up, "upload", dup)
    monkeypatch.setenv(up.TOKEN_ENV, TOKEN)
    assert up.run([str(_zip(tmp_path)), "--version", "1.2.3"]) == 0
