"""Deterministic Critic: checks deliverables and cited values with code, never with a model.

It never reads graders, tests or reference answers. Its inputs are the task text, the deliverable files (opened
the way a reviewer would open them) and, for traceability, the files a division says its numbers came from.

  * every deliverable is opened, zips are expanded, and generic defects are reported with evidence: missing,
    empty or unreadable files, placeholder and stub text, error values, spreadsheet formulas that were never
    calculated, empty PDFs, empty drawings, files the task names but the zip lacks
  * each value cited in an input table must appear in the cited file (`cited_value_issues`)

It reports findings. It does not choose between two answers; that is left to whoever reads the grading.
The earlier model rubric review is gone: a rubric judged by the same model adds tokens, not independence.
"""
from __future__ import annotations

import itertools
import json
import re
import subprocess
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .stubs import scan_path, xlsx_sheet_problems
from .tables import Row

PER_FILE_CHARS = 9_000
EXTS = r"xlsx|xlsm|csv|json|md|txt|pdf|dxf|docx|pptx|zip|py|png|svg|stl|yaml|yml|html"

from .stubs import PLACEHOLDER  # noqa: E402  (broader: also catches "Prose..." and "insert X here")
ERROR_VALUE = re.compile(r"#(?:REF!|DIV/0!|VALUE!|NAME\?|NUM!|NULL!)")
NAN_TOKEN = re.compile(r"\bnan\b", re.I)
FILENAME = re.compile(rf"[\w][\w\-.]*\.(?:{EXTS})\b", re.I)


# ------------------------------------------------------------------ data
@dataclass
class Issue:
    severity: str            # blocker | major | minor
    category: str
    where: str
    problem: str
    evidence: str = ""
    fix: str = ""
    source: str = "auto"     # auto | model

    def line(self) -> str:
        s = f"[{self.severity}/{self.category}] {self.where}: {self.problem}"
        if self.evidence:
            s += f" Evidence: {self.evidence}"
        if self.fix:
            s += f" Fix: {self.fix}"
        return s


@dataclass
class FileReport:
    name: str
    kind: str
    size: int
    summary: str = ""
    issues: list[Issue] = field(default_factory=list)
    limited: bool = False    # content could not be read here: do not judge content, only existence
    members: list[str] = field(default_factory=list)   # file names inside a zip


# ------------------------------------------------------------------ small helpers
def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n... [{len(text) - limit} chars omitted]"


def _snippets(rx: re.Pattern, text: str, n: int = 3) -> list[str]:
    out = []
    for m in rx.finditer(text):
        a, b = max(m.start() - 25, 0), min(m.end() + 25, len(text))
        out.append(text[a:b].replace("\n", " ").strip())
        if len(out) >= n:
            break
    return out


def _text_defects(where: str, text: str, kind: str) -> list[Issue]:
    issues: list[Issue] = []
    snips = _snippets(PLACEHOLDER, text)
    if snips:
        issues.append(Issue("major", "completeness", where, "placeholder text left in the file",
                            "; ".join(f"'{s}'" for s in snips), "replace each placeholder with the real content"))
    snips = _snippets(ERROR_VALUE, text)
    if snips:
        issues.append(Issue("major", "consistency", where, "spreadsheet error values appear in the content",
                            "; ".join(f"'{s}'" for s in snips), "fix the formulas or inputs that produce them"))
    if kind in ("md", "txt", "csv", "pdf", "docx", "pptx"):
        snips = _snippets(NAN_TOKEN, text)
        if snips:
            issues.append(Issue("major", "consistency", where, "'nan' appears where a number should be",
                                "; ".join(f"'{s}'" for s in snips), "find the empty or invalid input and compute the value"))
    return issues


# ------------------------------------------------------------------ per-type inspection
def _inspect_xlsx(path: Path, name: str) -> FileReport:
    import openpyxl
    r = FileReport(name, "xlsx", path.stat().st_size)
    try:
        wb = openpyxl.load_workbook(path)
    except Exception as e:
        r.limited = True
        r.issues.append(Issue("blocker", "format", name, "workbook cannot be opened", repr(e)[:200],
                              "regenerate it with openpyxl and reopen it to confirm"))
        return r
    try:
        wv = openpyxl.load_workbook(path, data_only=True)
    except Exception:
        wv = None
    lines, total_cells = [], 0
    for ws in wb.worksheets:
        wsv = wv[ws.title] if wv is not None else None
        formulas = uncached = 0
        errors: list[str] = []
        rows_out: list[str] = []
        for ri, row in enumerate(itertools.islice(ws.iter_rows(), 5000), 1):
            cells = []
            for c in row:
                v = c.value
                if v is None:
                    continue
                total_cells += 1
                shown = v
                if isinstance(v, str) and v.startswith("="):
                    formulas += 1
                    cached = wsv[c.coordinate].value if wsv is not None else None
                    if cached is None:
                        uncached += 1
                    else:
                        shown = f"{v} -> {cached!r}"
                else:
                    cached = None
                check = cached if cached is not None else v
                if isinstance(check, str) and ERROR_VALUE.search(check) and len(errors) < 3:
                    errors.append(f"{c.coordinate}={check}")
                if ri <= 40:
                    cells.append(f"{c.coordinate}={shown!r}")
            if cells:
                rows_out.append(" ".join(cells))
        lines.append(f"[sheet {ws.title!r} {ws.dimensions} formulas={formulas} uncalculated={uncached}]")
        lines.extend(rows_out)
        if uncached:
            r.issues.append(Issue("major", "format", f"{name}:{ws.title}",
                                  f"{uncached} formula cells have no stored value (the file was never recalculated)",
                                  "readers that load stored values see these cells as empty",
                                  "write the computed numbers (or recalculate with LibreOffice headless) so values are stored"))
        if errors:
            r.issues.append(Issue("major", "consistency", f"{name}:{ws.title}", "error values in cells",
                                  ", ".join(errors), "fix the formulas or inputs"))
    if total_cells == 0:
        r.issues.append(Issue("blocker", "completeness", name, "workbook has no cell content", "", "write the schedule data"))
    r.summary = _clip("\n".join(lines), PER_FILE_CHARS)
    return r


def _pdf_text(path: Path) -> tuple[str | None, int]:
    raw = path.read_bytes()
    pages = len(re.findall(rb"/Type\s*/Page(?![s\w])", raw))
    try:
        p = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=60)
        if p.returncode == 0:
            return p.stdout, pages
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        from pypdf import PdfReader
        rd = PdfReader(str(path))
        return "\n".join((pg.extract_text() or "") for pg in rd.pages), len(rd.pages)
    except Exception:
        return None, pages


def _inspect_pdf(path: Path, name: str) -> FileReport:
    r = FileReport(name, "pdf", path.stat().st_size)
    if not path.read_bytes()[:5].startswith(b"%PDF"):
        r.limited = True
        r.issues.append(Issue("blocker", "format", name, "file is not a valid PDF (missing %PDF header)", "",
                              "regenerate the PDF and reopen it to confirm"))
        return r
    text, pages = _pdf_text(path)
    if text is None:
        r.limited = True
        r.summary = f"(PDF, {pages or '?'} pages; text could not be extracted in this environment)"
        return r
    r.summary = f"[pdf pages={pages}]\n" + _clip(text, PER_FILE_CHARS)
    if len(text.strip()) < 100:
        r.issues.append(Issue("major", "completeness", name, "PDF has almost no extractable text",
                              f"{len(text.strip())} characters over {pages} page(s)",
                              "make sure the calculations are written as real text, not images or empty pages"))
    r.issues += _text_defects(name, text, "pdf")
    return r


def _inspect_dxf(path: Path, name: str) -> FileReport:
    r = FileReport(name, "dxf", path.stat().st_size)
    raw = path.read_bytes()
    if raw.startswith(b"AutoCAD Binary DXF"):
        r.limited = True
        r.summary = "(binary DXF; content not readable here)"
        return r
    lines = raw.decode("utf-8", "replace").splitlines()
    section, expect_name, want_units, units = None, False, False, None
    counts: Counter = Counter()
    layers: Counter = Counter()
    texts: list[str] = []
    xs: list[float] = []
    ys: list[float] = []
    etype = ""
    comments: list[str] = []
    for i in range(0, len(lines) - 1, 2):
        code, val = lines[i].strip(), lines[i + 1].strip()
        if code == "999" and len(comments) < 20:          # a DXF comment: models leave "placeholder DXF" notes here
            comments.append(val)
            continue
        if code == "0" and val == "SECTION":
            expect_name = True
            continue
        if expect_name and code == "2":
            section, expect_name = val, False
            continue
        if code == "0" and val == "ENDSEC":
            section = None
            continue
        if section == "HEADER":
            if code == "9" and val == "$INSUNITS":
                want_units = True
            elif want_units and code == "70":
                units, want_units = val, False
        elif section == "ENTITIES":
            if code == "0":
                etype = val
                counts[etype] += 1
            elif code == "8":
                layers[val] += 1
            elif code == "1" and etype in ("TEXT", "MTEXT", "ATTRIB") and len(texts) < 30:
                texts.append(val)
            elif code in ("10", "11"):
                try:
                    xs.append(float(val))
                except ValueError:
                    pass
            elif code in ("20", "21"):
                try:
                    ys.append(float(val))
                except ValueError:
                    pass
    n = sum(counts.values())
    if n == 0:
        r.issues.append(Issue("blocker", "completeness", name, "drawing has no entities", "ENTITIES section is empty or missing",
                              "draw the plan geometry and annotations, then reopen the file to confirm"))
    bbox = f"x {min(xs):.1f}..{max(xs):.1f}, y {min(ys):.1f}..{max(ys):.1f}" if xs and ys else "n/a"
    r.summary = (f"[dxf entities={n} types={dict(counts)} layers={dict(layers)} units(INSUNITS)={units} extents={bbox}]\n"
                 f"text: {texts}")
    r.issues += _text_defects(name, " ".join(texts + comments), "dxf")
    from .stubs import SELF_ADMIT
    hit = SELF_ADMIT.search(" ".join(texts + comments))
    if hit:
        r.issues.append(Issue("major", "completeness", name, "the drawing says it is not the real thing", hit.group(0),
                              "draw the real geometry from the source files"))
    return r


def _office_text(path: Path, kind: str) -> str:
    with zipfile.ZipFile(path) as z:
        if kind == "docx":
            xml = z.read("word/document.xml").decode("utf-8", "replace")
            xml = re.sub(r"</w:p>", "\n", xml)
            return re.sub(r"<[^>]+>", "", xml)
        out = []
        for n in sorted(x for x in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", x)):
            xml = z.read(n).decode("utf-8", "replace")
            out.append(f"[{n}] " + " ".join(re.findall(r"<a:t>([^<]*)</a:t>", xml)))
        return "\n".join(out)


def _inspect_text(path: Path, name: str, kind: str) -> FileReport:
    r = FileReport(name, kind, path.stat().st_size)
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        r.limited = True
        r.issues.append(Issue("major", "format", name, f"{kind} file is not valid UTF-8 text", "", "re-save it as UTF-8"))
        return r
    if kind in ("md", "txt") and not text.strip():
        r.issues.append(Issue("blocker", "completeness", name, "file has no content (only whitespace)", f"{len(text)} characters",
                              "write the content"))
    if kind == "json":
        try:
            json.loads(text)
        except json.JSONDecodeError as e:
            r.issues.append(Issue("blocker", "format", name, "invalid JSON", str(e)[:160], "fix the syntax"))
    r.summary = _clip(text, PER_FILE_CHARS)
    r.issues += _text_defects(name, text, kind)
    return r


def inspect_path(path: Path, name: str, depth: int = 0) -> FileReport:
    """Open one file like a reviewer would. Never raises."""
    if not path.exists():
        return FileReport(name, "missing", 0, "(missing)",
                          [Issue("blocker", "completeness", name, "required file does not exist", "", "create it")])
    if path.is_dir():
        files = [p for p in sorted(path.rglob("*")) if p.is_file()][:50]
        r = FileReport(name, "dir", 0, "directory: " + ", ".join(str(p.relative_to(path)) for p in files))
        for p in files:
            sub = inspect_path(p, f"{name}/{p.relative_to(path)}", depth + 1)
            r.issues += sub.issues
            r.summary += f"\n\n=== {sub.name} ===\n{sub.summary}"
        return r
    size = path.stat().st_size
    if size == 0:
        return FileReport(name, "empty", 0, "(empty file)",
                          [Issue("blocker", "completeness", name, "file is empty", "0 bytes", "write the content")])
    ext = path.suffix.lower().lstrip(".")
    try:
        if ext in ("xlsx", "xlsm"):
            return _inspect_xlsx(path, name)
        if ext == "pdf":
            return _inspect_pdf(path, name)
        if ext == "dxf":
            return _inspect_dxf(path, name)
        if ext == "zip":
            return _inspect_zip(path, name, depth)
        if ext in ("docx", "pptx"):
            text = _office_text(path, ext)
            r = FileReport(name, ext, size, _clip(text, PER_FILE_CHARS))
            if not text.strip():
                r.issues.append(Issue("major", "completeness", name, f"{ext} has no text", "", "write the content"))
            r.issues += _text_defects(name, text, ext)
            return r
        if ext in ("md", "txt", "csv", "json", "py", "yaml", "yml", "html", "svg"):
            return _inspect_text(path, name, ext if ext in ("md", "txt", "csv", "json") else "txt")
    except Exception as e:   # a reviewer bug must never crash the run
        return FileReport(name, ext or "file", size, f"(could not inspect: {e!r})", limited=True)
    return FileReport(name, ext or "file", size, f"(binary file, {size} bytes)", limited=True)


def _inspect_zip(path: Path, name: str, depth: int) -> FileReport:
    r = FileReport(name, "zip", path.stat().st_size)
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        r.limited = True
        r.issues.append(Issue("blocker", "format", name, "not a valid zip archive", str(e)[:160], "recreate the zip and reopen it to confirm"))
        return r
    with z:
        bad = z.testzip()
        if bad:
            r.issues.append(Issue("blocker", "format", name, "zip member is corrupt", bad, "recreate the zip"))
        members = [i for i in z.infolist() if not i.is_dir() and "__MACOSX" not in i.filename]
        names = [i.filename for i in members]
        r.members = names
        r.summary = "zip members: " + ", ".join(f"{i.filename} ({i.file_size} B)" for i in members)
        dup = [n for n, c in Counter(names).items() if c > 1]
        if dup:
            r.issues.append(Issue("major", "format", name, "duplicate member names in the zip", ", ".join(dup), "write each file once"))
        nested = [n for n in names if "/" in n]
        if names and nested:
            r.issues.append(Issue("minor", "format", name, "members are inside a subfolder instead of the zip root",
                                  ", ".join(nested[:4]), "put the files at the zip root unless the task asks for a folder"))
        if depth >= 1:
            return r
        with tempfile.TemporaryDirectory() as tmp:
            for idx, info in enumerate(members[:30]):
                base = Path(info.filename).name
                dest = Path(tmp) / f"{idx}_{base}"
                try:
                    dest.write_bytes(z.read(info))
                except Exception as e:
                    r.issues.append(Issue("major", "format", f"{name}!{info.filename}", "member cannot be read", repr(e)[:120], "recreate the zip"))
                    continue
                sub = inspect_path(dest, f"{name}!{info.filename}", depth + 1)
                r.issues += sub.issues
                r.summary += f"\n\n=== {sub.name} ===\n{sub.summary}"
    return r


# ------------------------------------------------------------------ task-text hints
DELIVERY_SENTENCE = re.compile(r"\b(exactly|deliverable\w*|submission|submit\w*|must contain)\b", re.I)
LIST_LINE = re.compile(r"^\s*(?:[-*\u2022+]|\d+[.)]|[a-zA-Z][.)])\s+\S")
# a file named as something to READ ("see task.md", "inputs in data.xlsx") is an input, not a deliverable
READ_CONTEXT = re.compile(r"\b(?:see|read|reads|open|from|per|using|inputs?|provided|given|attached|refer(?:ence[sd]?)?|according to)\b[^.\n:]{0,40}$",
                          re.I)


def _names_in(text: str, *, skip_inputs: bool = True) -> set[str]:
    out = set()
    for m in FILENAME.finditer(text):
        if skip_inputs and READ_CONTEXT.search(text[:m.start()][-60:]):
            continue
        out.add(m.group(0).lower())
    return out


def named_deliverables_ex(spec: str, inputs: set[str] | None = None) -> tuple[set[str], bool, bool]:
    """(names, says 'exactly', names came from a bullet or numbered list).

    A delivery sentence ('... exactly these files:') also claims the list lines that follow it, with blank lines
    allowed in between; the list ends at the first line that is not a list item. Names that sit after 'see', 'read',
    'from' ... and names of files that already exist as inputs are not deliverables."""
    inputs = {i.lower() for i in (inputs or set())}
    names: set[str] = set()
    exact = structured = False
    in_block = pending_exact = False
    for line in spec.splitlines():
        if not line.strip():
            continue                                   # blank lines do not end a list
        if in_block and LIST_LINE.match(line):
            found = _names_in(line, skip_inputs=False) - inputs
            if found:
                names |= found
                structured = True
                exact = exact or pending_exact         # "contains exactly the following:" then the names on the list lines
            continue
        in_block = pending_exact = False
        for sent in re.split(r"(?<=[.!?])\s+", line):
            if DELIVERY_SENTENCE.search(sent):
                says_exact = bool(re.search(r"\bexactly\b", sent, re.I))
                found = _names_in(sent) - inputs
                if found:
                    names |= found
                    exact = exact or says_exact
                in_block, pending_exact = True, says_exact or pending_exact    # the list lines below belong to this sentence
            elif sent.strip():
                in_block = pending_exact = False
    return names, exact, structured


def named_deliverables(spec: str) -> tuple[set[str], bool]:
    """File names in sentences about what to deliver, and whether such a sentence says 'exactly'."""
    names, exact, _ = named_deliverables_ex(spec)
    return names, exact


def naming_issues(spec: str, produced: set[str], inputs: set[str] | None = None) -> list[Issue]:
    """Only when the task says 'exactly': compare the named files with what the archive holds.

    These are heuristics over free text, so they never say 'remove': a wrong guess must not delete a correct file.
    A missing file is a major finding only when the names came from an explicit list; an extra file is only minor."""
    wanted, exact, structured = named_deliverables_ex(spec, inputs)
    if not (wanted and exact and produced):
        return []
    produced = {p.lower() for p in produced}
    issues = []
    missing = sorted(w for w in wanted if w not in produced and not w.startswith("submission"))
    if missing:
        issues.append(Issue("major" if structured else "minor", "completeness", "deliverable",
                            "the task seems to name files that are not in the delivered archive (heuristic)",
                            ", ".join(missing), "re-read the task text; add or rename a file only if the task really asks for it",
                            source="heuristic"))
    extra = sorted(p for p in produced if p not in wanted)
    if extra:
        issues.append(Issue("minor", "format", "deliverable", "the task says 'exactly'; these files are not in the names I found (heuristic)",
                            ", ".join(extra), "check the task text before changing anything; never delete a file only because of this note",
                            source="heuristic"))
    return issues


# ------------------------------------------------------------------ the text of a file, for cited-value checks
NUMBER = re.compile(r"[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?|[-+−]?\.\d+")
MAX_CELLS = 200_000
CITE_RTOL = 1e-6          # a cited value is copied, so it must match to the digits the file shows


def file_text(path: Path) -> str | None:
    """All the text a reader could see in a file (every spreadsheet cell, every PDF page); None if unreadable here."""
    ext = path.suffix.lower().lstrip(".")
    try:
        if ext in ("xlsx", "xlsm"):
            import openpyxl
            wb, wv = openpyxl.load_workbook(path), openpyxl.load_workbook(path, data_only=True)
            out, n = [], 0
            for ws in wb.worksheets:
                for row in ws.iter_rows():
                    for c in row:
                        if c.value is None:
                            continue
                        n += 1
                        cached = wv[ws.title][c.coordinate].value
                        out.append(str(cached if cached is not None else c.value))
                if n > MAX_CELLS:
                    break
            return "\n".join(out)
        if ext == "pdf":
            return _pdf_text(path)[0]
        if ext in ("docx", "pptx"):
            return _office_text(path, ext)
        if ext in ("md", "txt", "csv", "tsv", "json", "py", "yaml", "yml", "html", "svg", "dxf", "xml", "rst"):
            return path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    return None


def numbers_in(text: str) -> list[float]:
    out = []
    for m in NUMBER.finditer(text):
        try:
            out.append(abs(float(m.group(0).replace(",", "").replace("−", "-"))))
        except ValueError:
            continue
    return out


def value_in_text(value, text: str, numbers: list[float] | None = None) -> bool:
    """Does the cited value appear in the text? Numbers match by magnitude, so '(12.5)' and '-12.5' both show 12.5."""
    if isinstance(value, bool):
        return str(value).lower() in text.lower()
    if isinstance(value, (int, float)):
        v = abs(float(value))
        return any(abs(v - n) <= max(1e-12, CITE_RTOL * max(v, n)) for n in (numbers if numbers is not None else numbers_in(text)))
    needle = re.sub(r"\s+", " ", str(value)).strip().lower()
    return bool(needle) and needle in re.sub(r"\s+", " ", text).lower()


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).replace("\u2212", "-")).strip().lower()


def quote_in_text(quote: str, text: str) -> bool:
    """The quote appears in the file, ignoring case and runs of whitespace. This catches misread or invented numbers,
    not a wrong but real table row."""
    q = _squash(quote).strip("\"'.… ")
    return not q or q in _squash(text)


def excerpt_around(row: Row, read: Callable[[str], bytes], width: int = 220) -> str:
    """The text around a row's citation: the quote if it is in the file, else the value. Empty when the file cannot be read."""
    if not row.source_file:
        return "(no source cited)"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / ("cited" + (Path(row.source_file).suffix or ".bin"))
            dest.write_bytes(read(row.source_file))
            text = file_text(dest)
    except Exception:
        return "(cited file could not be read)"
    if not text:
        return "(cited file is not readable as text here)"
    flat = re.sub(r"\s+", " ", text)
    at = -1
    if row.quote:
        at = flat.lower().find(_squash(row.quote).strip("\"'.… "))
    if at < 0 and not isinstance(row.value, bool):
        needle = _fmt_num(row.value)
        at = flat.find(needle) if needle else -1
    if at < 0:
        return "(neither the quote nor the value was found in the cited file)"
    return "..." + flat[max(0, at - width // 2): at + width // 2].strip() + "..."


def _fmt_num(v) -> str:
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def cited_value_issues(rows: list[Row], read: Callable[[str], bytes], limit: int = 20) -> list[Issue]:
    """Each row's value must appear in the file the row cites. `read(path)` fetches the file's bytes.

    Checks the whole file, not the cited location: a location is free text ('p3 table 2', 'B7'). Rows without
    a source file are not checked here. Findings are reported, never used to choose between two answers."""
    cache: dict[str, tuple[str | None, list[float]]] = {}
    issues: list[Issue] = []
    for r in rows:
        if not r.source_file or len(issues) >= limit:
            continue
        if r.source_file not in cache:
            text = None
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    dest = Path(tmp) / ("cited" + (Path(r.source_file).suffix or ".bin"))
                    dest.write_bytes(read(r.source_file))
                    text = file_text(dest)
            except Exception as e:                       # the file is not readable: say so once
                issues.append(Issue("minor", "traceability", r.source_file, "cited file could not be read",
                                    repr(e)[:120], "cite a file that exists in the task's files"))
                cache[r.source_file] = (None, [])
                continue
            cache[r.source_file] = (text, numbers_in(text) if text is not None else [])
            if text is None:
                issues.append(Issue("minor", "traceability", r.source_file,
                                    "cited file is not readable as text here, so its values were not checked", "", ""))
        text, nums = cache[r.source_file]
        if text is not None and r.quote and not quote_in_text(r.quote, text):
            issues.append(Issue("major", "traceability", r.source_file,
                                f"the quote for {r.quantity} does not appear in the cited file: {r.quote[:80]!r}",
                                f"cited location: {r.location or '(none)'}",
                                "copy the quote from the file as it prints it, or correct the citation"))
        if text is not None and not value_in_text(r.value, text, nums):
            issues.append(Issue("major", "traceability", r.source_file,
                                f"{r.quantity} = {r.value} {r.unit} does not appear in the cited file".replace("  ", " "),
                                f"cited location: {r.location or '(none)'}",
                                "re-read the file and correct the value or the citation"))
    return issues


# ------------------------------------------------------------------ the Critic
RANK = {"blocker": 0, "major": 1, "minor": 2}


# a task that demands live formulas (and may say that a workbook without cached values is fine) must not be told to paste values
FORMULAS_REQUIRED = re.compile(r"\blive formulas?\b|\bmust be formulas\b|\bwithout cached values\b|\brecalculates? the workbook\b|"
                               r"\bformulas? referencing\b|\bnot hard-?coded\b", re.I)


class Critic:
    """Deterministic review of the deliverables. `review()` returns every finding; `blocking()` the ones that matter."""

    def __init__(self, workdir: str | Path, spec_text: str, deliverables: list[str],
                 final_message: Callable[[], str] | None = None, inputs: set[str] | None = None):
        self.workdir, self.spec, self.deliverables = Path(workdir), spec_text, list(deliverables)
        self.inputs = {i.lower() for i in (inputs or set())}      # names of files the task provides (never deliverables)
        self.final_message = final_message          # None: no final message to judge (the harness writes its own)

    def inspect(self) -> list[FileReport]:
        return [inspect_path(self.workdir / rel, rel) for rel in self.deliverables]

    @staticmethod
    def produced_names(reports: list[FileReport]) -> set[str]:
        names: set[str] = set()
        for r in reports:
            if r.kind == "zip":
                names |= {Path(m).name.lower() for m in r.members}
            else:
                names.add(Path(r.name).name.lower())
        return names

    def _final_message_issues(self, produced: set[str]) -> list[Issue]:
        msg = (self.final_message() if self.final_message else "").strip()
        if self.final_message is None:
            return []
        if not msg:
            return [Issue("major", "final_message", "final message", "no final message: graders read it next to the files",
                          "", "end with a summary of what was delivered, key results, assumptions and caveats")]
        spec_names = {m.group(0).lower() for m in FILENAME.finditer(self.spec)}
        stray = sorted({m.group(0).lower() for m in FILENAME.finditer(msg)} - produced - spec_names)
        if stray and produced:
            return [Issue("major", "final_message", "final message", "it names files that are not in the deliverable",
                          ", ".join(stray[:5]), "correct the message or add the files")]
        return []

    def _stub_issues(self) -> list[Issue]:
        out = []
        for rel in self.deliverables:
            p = self.workdir / rel
            if not p.exists():
                continue                                  # inspect_path already reports a missing file
            for f in scan_path(p, rel):
                if "placeholder text" not in f:           # those are reported by the inspection already
                    out.append(Issue("major", "completeness", rel, f))
            if p.suffix.lower() in (".xlsx", ".xlsm"):    # thin sheets only warn: some tasks do want a one-row sheet
                for f in xlsx_sheet_problems(p, rel):
                    out.append(Issue("minor", "completeness", rel, f))
        return out

    REPORT_EXT = {"pdf", "md", "docx", "txt"}

    def _thin_issues(self) -> list[Issue]:
        """A report far shorter than the task's own description of it is probably a stub. Heuristic: the bar is a tenth of
        the task text, at most 4000 characters, and only for a task text of 3000+ characters: a short task never demands a
        long report."""
        if len(self.spec) < 3000:
            return []
        bar = min(int(len(self.spec) * 0.1), 4000)
        out = []
        for rel in self.deliverables:
            p = self.workdir / rel
            ext = p.suffix.lower().lstrip(".")
            if ext not in self.REPORT_EXT or not p.is_file():
                continue
            if ext == "pdf" and not re.search(r"calc|report|basis|memo|narrative|summary|analysis|statement|notes?|spec|brief", p.stem, re.I):
                continue                                  # a drawing sheet saved as PDF has little text and is fine
            try:
                text = file_text(p)
            except Exception:
                continue
            if text is None:                              # not readable here: do not judge
                continue
            n = len(re.sub(r"\s+", " ", text).strip())
            if n < bar:
                out.append(Issue("major", "completeness", rel, f"the document is thin: {n} characters of text against about {bar} expected "
                                 "from the size of the task text (heuristic)", "", "cover every part of the task that asks for this "
                                 "document with real content; do not pad", source="heuristic"))
        return out

    def review(self) -> list[Issue]:
        try:
            reports = self.inspect()
            issues = [i for r in reports for i in r.issues]
            produced = self.produced_names(reports)
            issues += naming_issues(self.spec, produced, self.inputs) + self._final_message_issues(produced) + self._stub_issues() + self._thin_issues()
        except Exception as e:                            # a reviewer bug must never crash or block the run
            return [Issue("minor", "format", "critic", f"the review itself failed: {e!r}"[:200])]
        if FORMULAS_REQUIRED.search(self.spec):
            for i in issues:
                if "formula cells have no stored value" in i.problem:
                    i.severity = "minor"
                    i.fix = ("the task asks for live formulas: KEEP them as formulas (never replace them with pasted values); "
                             "an uncalculated workbook is acceptable when the task says so")
        return issues

    @staticmethod
    def blocking(issues: list[Issue]) -> list[Issue]:
        seen, out = set(), []
        for i in sorted((i for i in issues if i.severity in ("blocker", "major")), key=lambda i: RANK[i.severity]):
            key = (i.where, i.problem[:60].lower())
            if key not in seen:
                seen.add(key)
                out.append(i)
        return out
