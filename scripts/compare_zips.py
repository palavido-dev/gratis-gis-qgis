#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fail unless two zips hold the same files with the same contents.

Used by the catalog workflow to check that the zip attached to a GitHub
release is what CI builds from the tag. Compares entry names, sizes and
CRC32 values; timestamps are ignored on purpose, since two builds of the
same tree never agree on them.

    python scripts/compare_zips.py built.zip attached.zip
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path


def _entries(path: Path) -> dict[str, tuple[int, int]]:
    with zipfile.ZipFile(path) as zf:
        return {i.filename: (i.file_size, i.CRC) for i in zf.infolist() if not i.is_dir()}


def differences(a: Path, b: Path) -> list[str]:
    first, second = _entries(a), _entries(b)
    out = [f"only in {a.name}: {n}" for n in sorted(first.keys() - second.keys())]
    out += [f"only in {b.name}: {n}" for n in sorted(second.keys() - first.keys())]
    out += [
        f"different content: {n}"
        for n in sorted(first.keys() & second.keys())
        if first[n] != second[n]
    ]
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: compare_zips.py A.zip B.zip", file=sys.stderr)
        return 2
    diff = differences(Path(argv[0]), Path(argv[1]))
    if diff:
        print("::error::the attached zip does not match the build from the tag:")
        for line in diff[:50]:
            print(f"  {line}")
        return 1
    print("attached zip matches the build from the tag")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
