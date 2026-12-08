"""General-purpose Critic: tells the Writer what is wrong with its deliverables, on any task.

It never reads graders, tests or reference answers. Its only inputs are the task text, the deliverable files
(opened the way a reviewer would open them) and the Writer's final message. It has two layers:

  1. Deterministic inspection (no model): every deliverable is opened, zips are expanded, and generic defects are
     reported with evidence: missing/empty/unreadable files, placeholder text, error values, spreadsheet formulas
     that were never calculated, empty PDFs, empty drawings, files the task names but the zip lacks.
  2. A rubric review by the model in a fresh context (completeness, format, traceability, consistency,
     plausibility, assumptions, final message). Only blocker/major issues go back to the Writer.

It plugs in as an Auditor (controller.Auditor protocol) with `always_review = True`, so the controller consults it
even when every constraint already has a passing verifier. It is bounded: cfg.max_reviews rounds, it skips a
review when the deliverables are byte-identical to the last reviewed state, and a failing model call never blocks.
"""
from __future__ import annotations

import hashlib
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

from .config import Config
from .controller import AuditOutcome
from .llm import LLMClient, LLMError
from .tester import parse_json_block

PER_FILE_CHARS = 9_000
TOTAL_CHARS = 55_000
SPEC_CHARS = 20_000
MAX_ISSUES_BACK = 10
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
    for i in range(0, len(lines) - 1, 2):
        code, val = lines[i].strip(), lines[i + 1].strip()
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
    r.issues += _text_defects(name, " ".join(texts), "dxf")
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


def named_deliverables(spec: str) -> tuple[set[str], bool]:
    """File names in sentences about what to deliver, and whether such a sentence says 'exactly'."""
    names: set[str] = set()
    exact = False
    for sent in re.split(r"(?<=[.!?\n])\s+", spec):
        if DELIVERY_SENTENCE.search(sent):
            found = {m.group(0).lower() for m in FILENAME.finditer(sent)}
            if found:
                names |= found
                exact = exact or bool(re.search(r"\bexactly\b", sent, re.I))
    return names, exact


def naming_issues(spec: str, produced: set[str]) -> list[Issue]:
    """Only when the task says 'exactly': compare the named files with what the archive holds (heuristic)."""
    wanted, exact = named_deliverables(spec)
    if not (wanted and exact and produced):
        return []
    produced = {p.lower() for p in produced}
    issues = []
    missing = sorted(w for w in wanted if w not in produced and not w.startswith("submission"))
    if missing:
        issues.append(Issue("major", "completeness", "deliverable", "the task names files that are not in the delivered archive (heuristic)",
                            ", ".join(missing), "check the task text and add or rename the files"))
    extra = sorted(p for p in produced if p not in wanted)
    if extra:
        issues.append(Issue("major", "format", "deliverable", "the task says 'exactly' but other files are present (heuristic)",
                            ", ".join(extra), "remove files the task does not list"))
    return issues


# ------------------------------------------------------------------ the model review
CRITIC_SYSTEM = """You are the Critic, an independent reviewer of engineering and analysis deliverables. You did not produce them.
You see the task, the deliverable files as a reviewer would open them, the results of an automatic inspection, and the
author's final message. Never look for grading scripts, tests or reference answers; judge from the task and the files only.

Review against this rubric, in this order:
1 completeness: every file, section, table, quantity and question in the task is present; nothing requested is skipped.
2 format: exact file names, types and structure the task asks for; files open; units and labels as requested.
3 traceability: every key input comes from the governing source; where documents conflict or supersede each other the
  governing one was used; defaults with no stated source are flagged.
4 consistency: the same quantity has the same value in every file and in the final message; totals add up; units agree.
5 plausibility: magnitudes, signs and limits are sane; pass/fail statements show the numbers behind them.
6 assumptions: assumptions and open uncertainties are written down, not silently chosen.
7 final message: it says what was delivered, the key results, the assumptions and the caveats, and every claim in it is
  true of the files.

Rules: report only problems you can point to in the files. Quote the evidence (file, location, value). Do not approve what
you cannot see. Do not judge content of files marked as unreadable; judge only whether they exist. No style comments.
severity: blocker = missing or unusable deliverable or a direct contradiction of the task; major = a likely wrong result or
an unsupported key number; minor = small. Give at most 8 issues, most important first. Each needs a concrete fix.

Return ONLY JSON, no prose, no code fences:
{"verdict": "pass" | "revise",
 "issues": [{"severity": "blocker|major|minor", "category": "completeness|format|traceability|consistency|plausibility|assumptions|final_message",
             "where": "file and location", "problem": "...", "evidence": "...", "fix": "..."}]}"""


def _parse_issues(text: str) -> list[Issue]:
    d = parse_json_block(text)
    out = []
    for it in (d.get("issues") if isinstance(d, dict) else None) or []:
        if not isinstance(it, dict) or not str(it.get("problem", "")).strip():
            continue
        sev = str(it.get("severity", "major")).lower()
        out.append(Issue(sev if sev in ("blocker", "major", "minor") else "major",
                         str(it.get("category", "completeness")), str(it.get("where", "?")),
                         str(it["problem"]).strip(), str(it.get("evidence", "")).strip(), str(it.get("fix", "")).strip(), "model"))
    return out


class Critic:
    """Auditor-protocol object: audit(items) -> AuditOutcome. `inner` is an optional LLMAuditor for unverified items."""
    always_review = True

    def __init__(self, client: LLMClient, workdir: str | Path, spec_text: str, deliverables: list[str], cfg: Config,
                 final_message: Callable[[], str] | None = None, inner=None):
        self.client, self.workdir, self.spec = client, Path(workdir), spec_text
        self.deliverables, self.cfg = deliverables, cfg
        self.final_message = final_message or (lambda: "")
        self.inner = inner
        self.rounds = 0
        self.last_fp = ""
        self.max_rounds = getattr(cfg, "max_reviews", 3)

    # ------------------------------------------------------------------ pieces
    def fingerprint(self) -> str:
        h = hashlib.sha1()
        h.update(self.final_message().encode())
        for rel in self.deliverables:
            p = self.workdir / rel
            h.update(rel.encode())
            if p.is_file():
                h.update(p.read_bytes())
            elif p.is_dir():
                for q in sorted(p.rglob("*")):
                    if q.is_file():
                        h.update(str(q.relative_to(p)).encode() + q.read_bytes())
        return h.hexdigest()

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

    def _final_message_issues(self, spec: str, produced: set[str]) -> list[Issue]:
        msg = self.final_message().strip()
        if not msg:
            return [Issue("major", "final_message", "final message",
                          "no final message: rubric graders read it next to the files",
                          "", "end with a summary of what was delivered, key results, assumptions and caveats")]
        spec_names = {m.group(0).lower() for m in FILENAME.finditer(spec)}
        stray = sorted({m.group(0).lower() for m in FILENAME.finditer(msg)} - produced - spec_names)
        if stray and produced:
            return [Issue("major", "final_message", "final message", "it names files that are not in the deliverable",
                          ", ".join(stray[:5]), "correct the message or add the files")]
        return []

    def _files_block(self, reports: list[FileReport]) -> str:
        chunks, used = [], 0
        for r in reports:
            flag = " [UNREADABLE HERE: judge existence only]" if r.limited else ""
            body = r.summary
            if used + len(body) > TOTAL_CHARS:
                body = body[:max(TOTAL_CHARS - used, 0)] + "\n... [total size limit reached]"
            used += len(body)
            chunks.append(f"=== {r.name} ({r.kind}, {r.size} bytes){flag} ===\n{body}")
        return "\n\n".join(chunks)

    def _model_issues(self, reports: list[FileReport], auto: list[Issue]) -> tuple[list[Issue], int, float]:
        found = "\n".join(f"- {i.line()}" for i in auto) or "(none)"
        user = (f"TASK AND STANDARDS\n\n{_clip(self.spec, SPEC_CHARS)}\n\n"
                f"AUTOMATIC INSPECTION FINDINGS\n{found}\n\n"
                f"DELIVERABLE CONTENTS\n\n{self._files_block(reports)}\n\n"
                f"AUTHOR'S FINAL MESSAGE\n{self.final_message().strip() or '(empty)'}")
        tokens, cost = 0, 0.0
        for _ in range(2):   # one retry on unparseable output
            try:
                r = self.client.chat(CRITIC_SYSTEM, [{"role": "user", "content": user}], [], effort=self.cfg.effort_for("audit"))
            except LLMError:
                break
            tokens += r.tokens_in + r.tokens_out
            cost += self.client.cost(r)
            try:
                return _parse_issues(r.text), tokens, cost
            except (ValueError, AttributeError):
                continue
        return [], tokens, cost

    def _inner(self, items) -> AuditOutcome:
        if self.inner is not None and items:
            return self.inner.audit(items)
        return AuditOutcome(passed=True)

    # ------------------------------------------------------------------ Auditor protocol
    def audit(self, items) -> AuditOutcome:
        try:
            return self._audit(items)
        except LLMError:
            raise                                    # model outages are handled by the caller (entry.py)
        except Exception:                            # a reviewer bug must never crash or block the run
            return self._inner(items)

    def _audit(self, items) -> AuditOutcome:
        fp = self.fingerprint()
        if self.rounds >= self.max_rounds or (self.rounds > 0 and fp == self.last_fp):
            return self._inner(items)       # review budget spent, or nothing changed since the last review
        self.rounds += 1
        self.last_fp = fp
        reports = self.inspect()
        auto = [i for r in reports for i in r.issues]
        auto += naming_issues(self.spec, self.produced_names(reports))
        auto += self._final_message_issues(self.spec, self.produced_names(reports))
        model, tokens, cost = self._model_issues(reports, auto)
        every = auto + model
        rank = {"blocker": 0, "major": 1, "minor": 2}
        blocking = sorted((i for i in every if i.severity in ("blocker", "major")), key=lambda i: rank[i.severity])
        seen, lines = set(), []
        for i in blocking:
            key = (i.where, i.problem[:60].lower())
            if key not in seen:
                seen.add(key)
                lines.append(i.line())
        inner = self._inner(items)
        lines = lines[:MAX_ISSUES_BACK] + list(inner.issues)
        return AuditOutcome(passed=not lines, issues=lines, tokens=tokens + inner.tokens, cost=cost + inner.cost)
