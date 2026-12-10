import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import openpyxl

from ple_harness.critic import (Critic, cited_value_issues, file_text, inspect_path, named_deliverables, naming_issues,
                                numbers_in, value_in_text)
from ple_harness.tables import Row

SPEC = ("Write the deliverable to output/submission.zip. The deliverable must contain exactly three files: "
        "schedule.xlsx, plan.dxf and basis.md. Use the governing revision.")

DXF_EMPTY = "0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n1\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
DXF_OK = ("0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nWALL\n10\n0.0\n20\n0.0\n11\n60.0\n21\n0.0\n"
          "0\nTEXT\n8\nNOTE\n10\n5\n20\n5\n1\nShear wall S1\n0\nENDSEC\n0\nEOF\n")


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


def critic(tmp, msg=None):
    """msg=None: no final message to judge (the harness writes its own)."""
    return Critic(tmp, SPEC, ["output/submission.zip"], final_message=None if msg is None else (lambda: msg))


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
    assert Critic.blocking(critic(tmp_path).review()) == []


def test_findings_are_returned_by_code_alone(tmp_path):
    make_zip(tmp_path)
    blocking = Critic.blocking(critic(tmp_path).review())
    assert any("never recalculated" in i.line() for i in blocking)
    assert critic(tmp_path).review() == critic(tmp_path).review()       # deterministic: same files, same findings


def test_blocking_keeps_only_major_and_worse_without_repeats(tmp_path):
    make_zip(tmp_path)
    issues = critic(tmp_path).review()
    issues += issues                                                      # a repeated finding is shown once
    out = Critic.blocking(issues)
    assert out and all(i.severity in ("blocker", "major") for i in out)
    assert len(out) == len({(i.where, i.problem[:60].lower()) for i in out})


def test_missing_or_empty_deliverable_is_a_blocker(tmp_path):
    r = inspect_path(tmp_path / "nope.xlsx", "nope.xlsx")
    assert r.issues[0].severity == "blocker"
    (tmp_path / "e.md").write_text("")
    assert inspect_path(tmp_path / "e.md", "e.md").issues[0].severity == "blocker"


def test_empty_final_message_is_flagged_only_when_one_is_judged(tmp_path):
    make_zip(tmp_path, xlsx_formulas=False, dxf=DXF_OK, md="# Basis\nSome real content here for the basis.\n")
    assert any("final message" in i.line() for i in critic(tmp_path, msg="").review())
    assert not any("final message" in i.line() for i in critic(tmp_path).review())


def test_exactly_hint_compares_named_files():
    names, exact = named_deliverables(SPEC)
    assert exact and {"schedule.xlsx", "plan.dxf", "basis.md"} <= names
    issues = naming_issues(SPEC, {"schedule.xlsx", "plan.dxf", "notes.txt"})
    text = " ".join(i.line() for i in issues)
    assert "basis.md" in text and "notes.txt" in text
    assert naming_issues(SPEC, {"schedule.xlsx", "plan.dxf", "basis.md"}) == []


def test_reviewer_bug_does_not_crash_the_run(tmp_path, monkeypatch):
    make_zip(tmp_path)
    c = critic(tmp_path)
    monkeypatch.setattr(c, "inspect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    out = c.review()
    assert len(out) == 1 and out[0].severity == "minor" and Critic.blocking(out) == []


# ------------------------------------------------------------------ cited values must appear in the cited file
def test_value_in_text_matches_numbers_by_magnitude_and_text_loosely():
    text = "Design wind speed 115 mph. Load (12.5) kN. Area 1,250.5 m2. Mat'l: Grade  A36 steel."
    nums = numbers_in(text)
    assert value_in_text(115.0, text, nums) and value_in_text(-12.5, text, nums) and value_in_text(1250.5, text, nums)
    assert not value_in_text(116.0, text, nums) and not value_in_text(12.6, text, nums)
    assert value_in_text("grade a36 steel", text) and not value_in_text("grade a572", text)


def test_file_text_reads_spreadsheet_cells_and_plain_text(tmp_path):
    wb = openpyxl.Workbook()
    wb.active["B7"] = 42.5
    wb.save(tmp_path / "t.xlsx")
    (tmp_path / "n.md").write_text("span = 6 m")
    assert "42.5" in file_text(tmp_path / "t.xlsx") and "span = 6 m" in file_text(tmp_path / "n.md")
    (tmp_path / "x.bin").write_bytes(b"\x00\x01")
    assert file_text(tmp_path / "x.bin") is None


def test_cited_values_are_checked_against_the_cited_file(tmp_path):
    files = {"/task/basis.md": b"Design wind speed is 115 mph; span 6 m.", "/task/data.bin": b"\x00\x01"}
    rows = [Row("design wind speed", 115.0, "mph", "/task/basis.md", "line 1"),
            Row("span", 7.0, "m", "/task/basis.md", "line 1"),                 # not in the file
            Row("secret", 1.0, "m", "/task/data.bin", ""),                     # file cannot be read as text
            Row("uncited", 3.0, "m", "", "")]                                  # no source: not checked here

    def read(path):
        if path not in files:
            raise FileNotFoundError(path)
        return files[path]

    issues = cited_value_issues(rows + [Row("gone", 1.0, "m", "/task/missing.md", "")], read)
    by = {(i.severity, i.where): i for i in issues}
    assert ("major", "/task/basis.md") in by and "span = 7" in by[("major", "/task/basis.md")].problem
    assert not any("design wind speed" in i.problem for i in issues)
    assert ("minor", "/task/data.bin") in by and ("minor", "/task/missing.md") in by
    assert not any("uncited" in i.problem for i in issues)


def test_uncached_formulas_are_only_minor_when_the_task_demands_live_formulas(tmp_path):
    import openpyxl
    from ple_harness.critic import Critic
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Alternatives"
    ws.append(["a", "b", "total"]); ws.append([1, 2, "=A2+B2"])
    wb.save(tmp_path / "study.xlsx")
    plain = Critic(tmp_path, "Write study.xlsx with the schedule.", ["study.xlsx"]).review()
    live = Critic(tmp_path, "Write study.xlsx. Direct cost must be formulas referencing the cells; a workbook written "
                            "without cached values is acceptable.", ["study.xlsx"]).review()
    pick = lambda iss: [i for i in iss if "no stored value" in i.problem]
    assert pick(plain) and pick(plain)[0].severity == "major"
    assert pick(live) and pick(live)[0].severity == "minor" and "KEEP them as formulas" in pick(live)[0].fix
