import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import openpyxl

from ple_harness.config import Config
from ple_harness.critic import Critic, inspect_path, named_deliverables, naming_issues
from ple_harness.llm import LLMError, LLMResponse

SPEC = ("Write the deliverable to output/submission.zip. The deliverable must contain exactly three files: "
        "schedule.xlsx, plan.dxf and basis.md. Use the governing revision.")

DXF_EMPTY = "0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n1\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
DXF_OK = ("0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nWALL\n10\n0.0\n20\n0.0\n11\n60.0\n21\n0.0\n"
          "0\nTEXT\n8\nNOTE\n10\n5\n20\n5\n1\nShear wall S1\n0\nENDSEC\n0\nEOF\n")


class FakeClient:
    def __init__(self, replies=None, fail=False):
        self.replies, self.fail, self.calls = list(replies or []), fail, 0

    def chat(self, system, messages, tools=None, effort="medium", timeout=None):
        self.calls += 1
        if self.fail:
            raise LLMError("down")
        return LLMResponse(text=self.replies.pop(0) if self.replies else '{"verdict":"pass","issues":[]}')

    def cost(self, r):
        return 0.0


def make_zip(tmp: Path, xlsx_formulas=True, dxf=DXF_EMPTY, md="Results TBD\n") -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"], ws["A2"] = 5, 7
    ws["A3"] = "=A1+A2" if xlsx_formulas else 12
    wb.save(tmp / "schedule.xlsx")
    (tmp / "plan.dxf").write_text(dxf)
    (tmp / "basis.md").write_text(md)
    out = tmp / "output"
    out.mkdir()
    with zipfile.ZipFile(out / "submission.zip", "w") as z:
        for n in ("schedule.xlsx", "plan.dxf", "basis.md"):
            z.write(tmp / n, n)
    return out / "submission.zip"


def critic(tmp, client, msg="Done. See files.", rounds=3, **kw):
    cfg = Config(model="x", max_reviews=rounds)
    return Critic(client, tmp, SPEC, ["output/submission.zip"], cfg, final_message=lambda: msg, **kw)


def test_finds_generic_defects_in_a_zip(tmp_path):
    make_zip(tmp_path)
    r = inspect_path(tmp_path / "output/submission.zip", "output/submission.zip")
    text = " | ".join(i.line() for i in r.issues)
    assert "never recalculated" in text          # uncalculated formulas
    assert "no entities" in text                 # empty drawing
    assert "placeholder" in text                 # TBD in markdown
    assert r.members == ["schedule.xlsx", "plan.dxf", "basis.md"]


def test_clean_deliverable_has_no_blocking_findings(tmp_path):
    make_zip(tmp_path, xlsx_formulas=False, dxf=DXF_OK, md="# Basis\nWind pressure computed from the governing revision.\n")
    c = critic(tmp_path, FakeClient())
    out = c.audit([])
    assert out.passed and not out.issues


def test_issues_reach_the_writer_without_a_model(tmp_path):
    make_zip(tmp_path)
    out = critic(tmp_path, FakeClient(fail=True)).audit([])    # model down: deterministic findings still returned
    assert not out.passed
    assert any("never recalculated" in i for i in out.issues)


def test_model_issues_are_filtered_by_severity(tmp_path):
    make_zip(tmp_path, xlsx_formulas=False, dxf=DXF_OK, md="# Basis\nSome real content here for the basis.\n")
    reply = json.dumps({"verdict": "revise", "issues": [
        {"severity": "major", "category": "traceability", "where": "basis.md", "problem": "Kzt defaults to 1.0 with no source",
         "evidence": "line 3", "fix": "cite the topographic study"},
        {"severity": "minor", "category": "format", "where": "basis.md", "problem": "heading style", "evidence": "", "fix": ""}]})
    out = critic(tmp_path, FakeClient([reply])).audit([])
    assert len(out.issues) == 1 and "Kzt" in out.issues[0]


def test_unchanged_files_are_not_reviewed_twice(tmp_path):
    make_zip(tmp_path)
    client = FakeClient()
    c = critic(tmp_path, client)
    first = c.audit([])
    calls = client.calls
    second = c.audit([])                  # writer changed nothing: do not loop on the same findings
    assert not first.passed and second.passed and client.calls == calls


def test_review_rounds_are_capped(tmp_path):
    zp = make_zip(tmp_path)
    c = critic(tmp_path, FakeClient(), rounds=1)
    assert not c.audit([]).passed
    (tmp_path / "basis.md").write_text("changed\n")
    with zipfile.ZipFile(zp, "a") as z:
        z.writestr("extra.txt", "x")
    assert c.audit([]).passed             # budget spent: stops blocking


def test_missing_or_empty_deliverable_is_a_blocker(tmp_path):
    r = inspect_path(tmp_path / "nope.xlsx", "nope.xlsx")
    assert r.issues[0].severity == "blocker"
    (tmp_path / "e.md").write_text("")
    assert inspect_path(tmp_path / "e.md", "e.md").issues[0].severity == "blocker"


def test_empty_final_message_is_flagged(tmp_path):
    make_zip(tmp_path, xlsx_formulas=False, dxf=DXF_OK, md="# Basis\nSome real content here for the basis.\n")
    out = critic(tmp_path, FakeClient(), msg="").audit([])
    assert any("final message" in i for i in out.issues)


def test_exactly_hint_compares_named_files():
    names, exact = named_deliverables(SPEC)
    assert exact and {"schedule.xlsx", "plan.dxf", "basis.md"} <= names
    issues = naming_issues(SPEC, {"schedule.xlsx", "plan.dxf", "notes.txt"})
    text = " ".join(i.line() for i in issues)
    assert "basis.md" in text and "notes.txt" in text
    assert naming_issues(SPEC, {"schedule.xlsx", "plan.dxf", "basis.md"}) == []


def test_reviewer_bug_does_not_crash_the_run(tmp_path, monkeypatch):
    make_zip(tmp_path)
    c = critic(tmp_path, FakeClient())
    monkeypatch.setattr(c, "inspect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert c.audit([]).passed
