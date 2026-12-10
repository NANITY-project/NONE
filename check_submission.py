#!/usr/bin/env python3
"""Fail a submission that ships empty work: any worksheet with fewer than 2 populated rows, an empty file, an empty zip.

    python check_submission.py <submission.zip | folder | file.xlsx> [--min-rows 2]

Exit code 0 = clean, 1 = findings (printed one per line), 2 = nothing readable at that path.
Task-agnostic. Uses openpyxl and the standard library only; it has its own sheet reader and never touches any grader code.
Zips are opened, and zips inside zips, one level down.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ple_harness.stubs import MIN_SHEET_ROWS, xlsx_sheet_problems   # noqa: E402

SPREADSHEET_EXT = {".xlsx", ".xlsm"}


def check_file(path: Path, label: str, min_rows: int, depth: int = 0) -> list[str]:
    if path.stat().st_size == 0:
        return [f"{label}: file is empty"]
    ext = path.suffix.lower()
    if ext in SPREADSHEET_EXT:
        return xlsx_sheet_problems(path, label, min_rows)
    if ext == ".zip" and depth < 2:
        return check_zip(path, label, min_rows, depth + 1)
    return []


def check_zip(path: Path, label: str, min_rows: int, depth: int = 0) -> list[str]:
    out: list[str] = []
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return [f"{label}: not a readable zip"]
    with z, tempfile.TemporaryDirectory() as tmp:
        members = [i for i in z.infolist() if not i.is_dir() and "__MACOSX" not in i.filename]
        if not members:
            return [f"{label}: zip has no members"]
        for i in members:
            if i.file_size == 0:
                out.append(f"{label}/{i.filename}: zip member is empty")
                continue
            if Path(i.filename).suffix.lower() in SPREADSHEET_EXT | {".zip"}:
                target = Path(tmp) / f"m{len(out)}_{Path(i.filename).name}"
                target.write_bytes(z.read(i))
                out += check_file(target, f"{label}/{i.filename}", min_rows, depth)
    return out


def check_path(root: Path, min_rows: int = MIN_SHEET_ROWS) -> list[str]:
    if root.is_dir():
        out: list[str] = []
        for f in sorted(p for p in root.rglob("*") if p.is_file()):
            out += check_file(f, str(f.relative_to(root)), min_rows)
        return out
    return check_file(root, root.name, min_rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path")
    ap.add_argument("--min-rows", type=int, default=MIN_SHEET_ROWS)
    a = ap.parse_args(argv)
    root = Path(a.path)
    if not root.exists():
        print(f"check_submission: {root} does not exist", file=sys.stderr)
        return 2
    findings = check_path(root, a.min_rows)
    for f in findings:
        print("FAIL", f)
    if not findings:
        print("ok: no empty sheets, empty files or empty zip members")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
