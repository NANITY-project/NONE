"""Deterministic stub / placeholder scan for deliverables.

A file that only *looks* finished (a template line such as "Prose...", an empty section, a one-row CSV,
an empty zip member) must never be reported as clean. Stdlib only, plus openpyxl when present.
Used by the `no_stubs` hard check (entry.py) and by the Critic's text defects.
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

from .checks import CheckContext, CheckResult

# word-level markers (kept compatible with the Critic's old PLACEHOLDER pattern)
PLACEHOLDER = re.compile(
    r"\b(?:TODO|TBD|FIXME|XXX+|lorem ipsum|to be determined|placeholder|prose goes here|"
    r"(?:insert|add|enter|your|write)\b[^\n|]{0,30}\bhere)\b|\bprose\s*(?:\.{3}|\u2026)", re.I)
# the deliverable admits it is not the real thing ("dummy geometry", "approximated dimensions", "sample values").
# Narrow on purpose: "approximated" or "sample" alone are normal engineering words.
SELF_ADMIT = re.compile(
    r"\b(?:dummy|mock(?:-?up)?|fake|stand-?in|stubbed?|hard-?coded placeholder|"
    r"approximat\w+\s+(?:dimensions?|geometry|values?|layout|coordinates)|"
    r"sample\s+(?:data|values?|drawing|geometry|output|layout)|"
    r"not\s+(?:actually\s+)?(?:computed|calculated|verified))\b", re.I)
# a whole line (or table cell) that is only an ellipsis / bracketed filler
FILLER_LINE = re.compile(r"^\s*(?:[-*>#\s]*)(?:prose\s*(?:\.{3}|…)|\.{3,}|…|<\s*(?:\.{3}|…|[\w ]{1,20})\s*>|\[\s*(?:\.{3}|…)\s*\]|TBD|TODO|N/?A\??)\s*$", re.I)
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+\S")
TEXT_EXT = {"md", "txt", "csv", "json", "py", "yaml", "yml", "html", "svg", "tsv"}
MIN_CHARS = {"md": 40}      # only markdown reports: short txt/csv/json outputs can be genuine
MAX_FINDINGS = 12


def _snip(text: str, m: re.Match, pad: int = 25) -> str:
    a, b = max(m.start() - pad, 0), min(m.end() + pad, len(text))
    return text[a:b].replace("\n", " ").strip()


def scan_text(name: str, text: str, ext: str = "txt") -> list[str]:
    """Findings for one text body. Each is 'name: reason ("snippet")'."""
    out: list[str] = []
    for m in list(PLACEHOLDER.finditer(text))[:3]:
        out.append(f"{name}: placeholder text '{_snip(text, m)}'")
    for m in list(SELF_ADMIT.finditer(text))[:2]:
        out.append(f"{name}: placeholder text (self-admitted) '{_snip(text, m)}'")
    lines = text.splitlines()
    filler = [l.strip() for l in lines if FILLER_LINE.match(l) and l.strip()]
    if filler and ext in ("md", "txt", "html"):
        out.append(f"{name}: filler-only line(s) such as '{filler[0][:40]}'")
    if ext == "md":                       # a heading with nothing under it before the next heading / EOF
        empty = []
        for i, l in enumerate(lines):
            if HEADING.match(l):
                nxt = next((x for x in lines[i + 1:] if x.strip()), None)
                m2 = HEADING.match(nxt) if nxt else None
                # a parent heading directly above a deeper one is fine; same/shallower or EOF means empty
                if nxt is None or (m2 and len(m2.group(1)) <= len(HEADING.match(l).group(1))):
                    empty.append(l.strip()[:50])
        if empty:
            out.append(f"{name}: heading(s) with no content under them: {', '.join(empty[:3])}")
    body = re.sub(r"\s+", "", text)
    if ext in MIN_CHARS and len(body) < MIN_CHARS[ext]:
        out.append(f"{name}: file is a stub ({len(body)} non-space characters)")
    if ext == "json" and body in ("{}", "[]", "null", '""'):
        out.append(f"{name}: json holds no data")
    if ext in ("csv", "tsv") and len([l for l in lines if l.strip()]) < 2:
        out.append(f"{name}: table has no data rows")
    return out


def _office_text(path: Path) -> str:
    parts = []
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            if n.endswith(".xml") and (n.startswith("word/") or n.startswith("ppt/slides/")):
                parts.append(re.sub(r"<[^>]+>", " ", z.read(n).decode("utf-8", "ignore")))
    return "\n".join(parts)


MIN_SHEET_ROWS = 2      # a header plus at least one data row


def xlsx_sheet_problems(path: Path, name: str, min_rows: int = MIN_SHEET_ROWS) -> list[str]:
    """One finding per worksheet with fewer than `min_rows` populated rows (header-only and empty sheets). Never raises."""
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True)
    except Exception:
        return []
    out: list[str] = []
    try:
        for ws in wb.worksheets:
            n = 0
            for row in ws.iter_rows(values_only=True):
                if any(c is not None and str(c).strip() != "" for c in row):
                    n += 1
                    if n >= min_rows:
                        break
            if n < min_rows:
                out.append(f"{name}: sheet {ws.title!r} has {n} populated row(s); every sheet needs a header and at least "
                           f"{min_rows - 1} data row(s), compute and write it")
    finally:
        wb.close()
    return out


def _xlsx_text(path: Path) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True)
    cells = [str(c) for ws in wb.worksheets for row in ws.iter_rows(max_row=5000, values_only=True)
             for c in row if isinstance(c, str)]
    return "\n".join(cells)


def scan_path(path: Path, name: str, depth: int = 0) -> list[str]:
    """Never raises. Empty list = nothing suspicious found (or content not readable here)."""
    if not path.exists():
        return []                                    # the manifest check owns missing files
    ext = path.suffix.lower().lstrip(".")
    try:
        if path.stat().st_size == 0:
            return [f"{name}: file is empty"]
        if ext == "zip":
            if depth >= 1:
                return []
            out: list[str] = []
            with zipfile.ZipFile(path) as z:
                members = [i for i in z.infolist() if not i.is_dir() and "__MACOSX" not in i.filename]
                if not members:
                    return [f"{name}: zip has no members"]
                for i in members[:60]:
                    mext = Path(i.filename).suffix.lower().lstrip(".")
                    if i.file_size == 0:
                        out.append(f"{name}/{i.filename}: zip member is empty")
                    elif mext in TEXT_EXT:
                        out += scan_text(f"{name}/{i.filename}", z.read(i).decode("utf-8", "ignore"), mext)
                    elif mext in ("docx", "pptx", "xlsx"):
                        import io, tempfile
                        with tempfile.TemporaryDirectory() as tmp:
                            p = Path(tmp) / Path(i.filename).name
                            p.write_bytes(z.read(i))
                            out += scan_path(p, f"{name}/{i.filename}", depth + 1)
            return out
        if ext in TEXT_EXT:
            return scan_text(name, path.read_text("utf-8", "ignore"), ext)
        if ext in ("docx", "pptx"):
            text = _office_text(path)
            return scan_text(name, text, "txt") if text.strip() else [f"{name}: {ext} has no text"]
        if ext in ("xlsx", "xlsm"):
            return scan_text(name, _xlsx_text(path), "txt")
    except Exception:
        return []
    return []


def check_no_stubs(ctx: CheckContext, rels: list[str]) -> CheckResult:
    """Hard check: no deliverable may contain placeholder, filler or stub content."""
    if not rels:
        return CheckResult(passed=True, verified=False, detail="no deliverable files known, nothing was scanned")
    findings: list[str] = []
    for rel in rels:
        findings += scan_path(ctx.path(rel), rel)
    if findings:
        more = f" (+{len(findings) - MAX_FINDINGS} more)" if len(findings) > MAX_FINDINGS else ""
        return CheckResult(passed=False, detail="; ".join(findings[:MAX_FINDINGS]) + more
                           + " | replace every placeholder/stub with real, computed content")
    return CheckResult(passed=True, detail="ok")
