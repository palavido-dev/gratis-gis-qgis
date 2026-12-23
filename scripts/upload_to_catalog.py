#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Upload a built plugin zip to the official QGIS plugin catalog.

Used by .github/workflows/publish-catalog.yml, and runnable by hand:

    QGIS_PLUGINS_TOKEN=... python scripts/upload_to_catalog.py \\
        dist/gratisgis_qgis-1.0.8.zip --version 1.0.8

    python scripts/upload_to_catalog.py dist/gratisgis_qgis-1.0.8.zip \\
        --version 1.0.8 --dry-run          # needs no token

What it does, in order:

1. Checks the zip: one top-level folder, named like the catalog's
   package, holding ``metadata.txt`` and ``__init__.py``, and the
   metadata ``version=`` equals ``--version``.
2. Asks the catalog whether that version is already published. If so,
   it stops cleanly (exit 0): a re-run of a release never double-uploads.
3. POSTs the zip to ``/plugins/api/<package>/version/add/`` with the
   plugin's token as a Bearer header (the catalog's own upload API, see
   qgis-app/plugins/views.py ``version_create_api``). A rejection prints
   the catalog's message and exits 1.

The token comes from the QGIS_PLUGINS_TOKEN environment variable and is
never printed. Redirects are refused, so the token cannot be forwarded
to another host.

Standard library only, so the workflow needs no pip install.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

PACKAGE = "gratisgis_qgis"
DEFAULT_BASE = "https://plugins.qgis.org"
TOKEN_ENV = "QGIS_PLUGINS_TOKEN"

_VERSION_RE = re.compile(r"^version\s*=\s*([^\s#]+)", re.MULTILINE)

# Exit codes: 0 done or deliberately skipped, 1 rejected or invalid, 2 usage.
EXIT_OK = 0
EXIT_FAIL = 1


class CatalogError(Exception):
    """Something the caller should report and stop on."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def check_zip(zip_path: Path, version: str, package: str = PACKAGE) -> None:
    """Raise CatalogError unless the zip is a valid upload for ``version``."""
    if not zip_path.is_file():
        raise CatalogError(f"zip not found: {zip_path}")
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise CatalogError(f"{zip_path.name} is not a valid zip: {exc}") from exc
    with zf:
        names = [n for n in zf.namelist() if n and not n.startswith("/")]
        if len(names) != len(zf.namelist()):
            raise CatalogError("zip contains absolute paths")
        if any(".." in n.split("/") for n in names):
            raise CatalogError("zip contains parent-directory paths")
        tops = {n.split("/", 1)[0] for n in names}
        if tops != {package}:
            raise CatalogError(
                f"zip must hold exactly one top-level folder named {package!r}; "
                f"found {sorted(tops)}"
            )
        for required in (f"{package}/metadata.txt", f"{package}/__init__.py"):
            if required not in names:
                raise CatalogError(f"zip is missing {required}")
        text = zf.read(f"{package}/metadata.txt").decode("utf-8", "replace")
    match = _VERSION_RE.search(text)
    if not match:
        raise CatalogError("metadata.txt in the zip has no version= line")
    found = match.group(1).strip()
    if found != version:
        raise CatalogError(
            f"metadata.txt says version {found} but the release is {version}"
        )


def _read_error(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read().decode("utf-8", "replace")[:2000]
    except Exception:
        return ""


def version_exists(base: str, package: str, version: str) -> bool:
    """True when the catalog already serves this approved version."""
    url = f"{base}/plugins/{package}/version/{version}/json"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with _OPENER.open(request, timeout=30):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise CatalogError(
            f"catalog check failed: HTTP {exc.code} for {url}: {_read_error(exc)}"
        ) from exc
    except urllib.error.URLError as exc:
        raise CatalogError(f"catalog check failed: {exc.reason}") from exc


def _multipart(zip_path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="package"; '
        f'filename="{zip_path.name}"\r\n'
        "Content-Type: application/zip\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return head + zip_path.read_bytes() + tail, f"multipart/form-data; boundary={boundary}"


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text


def upload(base: str, package: str, zip_path: Path, token: str) -> dict[str, Any]:
    """POST the zip. Returns the catalog's JSON on success."""
    url = f"{base}/plugins/api/{package}/version/add/"
    body, content_type = _multipart(zip_path)
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "Accept": "application/json",
        },
    )
    try:
        with _OPENER.open(request, timeout=300) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = _scrub(_read_error(exc), token)
        if exc.code == 403:
            detail += (
                "\n(403 means the token is wrong, expired, revoked, or belongs to "
                "another plugin. Create a new token on the plugin's page and "
                f"update the {TOKEN_ENV} secret.)"
            )
        if exc.code in (301, 302, 303, 307, 308):
            detail += "\n(the catalog redirected the upload; refusing to follow it)"
        raise CatalogError(f"catalog rejected the upload: HTTP {exc.code}\n{detail}") from exc
    except urllib.error.URLError as exc:
        raise CatalogError(f"upload failed: {_scrub(str(exc.reason), token)}") from exc
    try:
        data = json.loads(raw)
    except ValueError:
        data = {"raw": raw[:500]}
    return data if isinstance(data, dict) else {"raw": raw[:500]}


def _already_there(message: str) -> bool:
    return "already exists" in message and "version number" in message


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("zip", type=Path, help="the plugin zip to upload")
    parser.add_argument("--version", required=True, help="expected plugin version, e.g. 1.0.8")
    parser.add_argument("--package", default=PACKAGE)
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--dry-run", action="store_true", help="check everything, upload nothing")
    args = parser.parse_args(argv)

    base = args.base_url.rstrip("/")
    token = os.environ.get(TOKEN_ENV, "").strip()

    try:
        check_zip(args.zip, args.version, args.package)
        print(f"zip ok: {args.zip.name} is {args.package} {args.version}")

        if version_exists(base, args.package, args.version):
            print(f"{args.package} {args.version} is already in the catalog; nothing to do.")
            return EXIT_OK

        if args.dry_run:
            state = "set" if token else "NOT set"
            print(
                f"dry run: would upload {args.zip.name} to {base} "
                f"(token {state}); nothing sent."
            )
            return EXIT_OK

        if not token:
            print(
                f"::warning::{TOKEN_ENV} is not set, so {args.package} {args.version} "
                "was NOT uploaded to the QGIS catalog. Add the secret and re-run "
                "the 'Publish to QGIS catalog' workflow for this release."
            )
            return EXIT_OK

        result = upload(base, args.package, args.zip, token)
    except CatalogError as exc:
        message = _scrub(str(exc), token)
        if _already_there(message):
            print(
                f"{args.package} {args.version} is already in the catalog "
                "(pending or approved); nothing to do."
            )
            return EXIT_OK
        print(f"::error::{message}")
        return EXIT_FAIL

    print(f"uploaded {args.package} {args.version}")
    for key in ("message", "validation_status", "approved", "scan_url"):
        if key in result:
            print(f"  {key}: {result[key]}")
    for warning in result.get("warnings", []) or []:
        print(f"::warning::catalog: {warning}")
    print("The QGIS team may still need to approve the new version.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
