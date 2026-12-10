"""Regression tests for the first real-kit dev run (wind-diaphragm-shear): B1, B2, B3, B4, B8."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ple_harness.compare import compare_tables
from ple_harness.critic import Critic, naming_issues
from ple_harness.division import complete_decisions, judged_ids
from ple_harness.division import Tally
from ple_harness.entry import debug_dump
from ple_harness.llm import LLMResponse
from ple_harness.tables import Row

FIVE = ["design_basis.md", "calculations.pdf", "constraint_register.xlsx", "lateral_schedule.xlsx", "lateral_layout.dxf"]
LIST = "\n".join(f"- {n}" for n in FIVE)
NUM = "\n".join(f"{i}. {n}" for i, n in enumerate(FIVE, 1))
LAYOUTS = {
    "bullets after a period": f"Read task.md first. Your submission.zip must contain exactly these files.\n\n{LIST}\n",
    "bullets after a colon": f"Package everything into submission.zip. It contains exactly the following:\n\n{LIST}\n",
    "numbered, input in the same sentence": f"The deliverable is submission.zip, with exactly these files (see task.md for inputs).\n{NUM}\n",
}


# ---------------------------------------------------------------- B1
@pytest.mark.parametrize("layout", LAYOUTS)
def test_b1_file_names_on_list_lines_are_read_and_inputs_are_not_deliverables(layout):
    assert naming_issues(LAYOUTS[layout], set(FIVE)) == []          # was: two false major findings


def test_b1_a_really_missing_file_is_still_found_and_extras_never_say_remove():
    spec = LAYOUTS["bullets after a colon"]
    miss = naming_issues(spec, set(FIVE) - {"lateral_layout.dxf"})
    assert [i.severity for i in miss] == ["major"] and "lateral_layout.dxf" in miss[0].evidence
    extra = naming_issues(spec, set(FIVE) | {"scratch.txt"})
    assert [i.severity for i in extra] == ["minor"] and "remove files" not in extra[0].fix.lower()


def test_b1_names_taken_from_free_text_only_are_a_minor_hint():
    spec = "Your submission must contain exactly report.pdf and sheet.xlsx."
    issues = naming_issues(spec, {"report.pdf"})
    assert issues and all(i.severity == "minor" for i in issues)


def test_b1_known_input_names_are_ignored():
    spec = "Deliver exactly the files below.\n- out.csv\n- data_in.csv"
    assert naming_issues(spec, {"out.csv"}, inputs={"data_in.csv"}) == []


# ---------------------------------------------------------------- B8
def test_b8_self_admitted_placeholder_in_a_dxf_comment_and_a_thin_report_block(tmp_path):
    (tmp_path / "lay.dxf").write_text("999\nplaceholder DXF, approximated dimensions\n0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n"
                                      "10\n0\n20\n0\n11\n1\n21\n1\n0\nENDSEC\n0\nEOF\n")
    (tmp_path / "design_basis.md").write_text("# Basis\n\n" + "Short note. " * 3)
    blocking = Critic.blocking(Critic(tmp_path, "Write the design basis. " * 300, ["lay.dxf", "design_basis.md"]).review())
    text = " ".join(i.line() for i in blocking)
    assert "approximated dimensions" in text and "thin" in text


def test_b8_a_short_task_never_demands_a_long_report(tmp_path):
    (tmp_path / "r.md").write_text("# Result\n\nThe length is 2.5 m, read from the brief, line 1.\n")
    assert not [i for i in Critic(tmp_path, "State the length.", ["r.md"]).review() if "thin" in i.problem]


def test_b8_words_like_approximated_alone_are_not_flagged(tmp_path):
    (tmp_path / "r.md").write_text("# Method\n\nThe plate is approximated by four-node elements; a sample calculation follows below, "
                                   "with every step shown for the reader to check.\n")
    assert not [i for i in Critic(tmp_path, "State the method.", ["r.md"]).review() if "real thing" in i.problem or "placeholder" in i.problem]


# ---------------------------------------------------------------- B2
def row(q, v, unit="m"):
    return Row(quantity=q, value=v, unit=unit)


def make_cmp():
    return compare_tables([], [row("a", 1.0), row("b", 2.0), row("c", 3.0)], [], [row("a", 9.0), row("b", 2.0), row("d", 5.0)])


def test_b2_differences_are_numbered_the_same_way_in_items_and_text():
    c = make_cmp()
    items = c.items()
    assert [i["id"] for i in items] == [1, 2, 3] and items[0]["quantity"] == "a"
    text = c.render(numbered=True)
    assert all(f"#{i['id']} " in text for i in items) and "#" not in c.render()


def test_b2_judged_ids_accepts_id_or_name_and_rejects_bad_verdicts():
    items = make_cmp().items()
    done = judged_ids(items, [{"id": 1, "wrong_side": "RAW"}, {"quantity": "c", "wrong_side": "engine"},
                              {"id": 3, "wrong_side": "maybe"}, {"id": 99, "wrong_side": "raw"}])
    assert set(done) == {1, 2} or set(done) == {1, 3}              # "c" pairs with the engine-only row of that name
    assert done[1]["wrong_side"] == "raw"


class FakeClient:
    def __init__(self, text=None, boom=False):
        self.text, self.boom, self.calls = text, boom, 0

    def cost(self, r):
        return 0.0

    def chat(self, system, messages, tools, effort="medium", **kw):
        self.calls += 1
        if self.boom:
            raise RuntimeError("endpoint down")
        return LLMResponse(text=self.text, tool_calls=[], tokens_in=5, tokens_out=5)


def test_b2_missing_verdicts_are_asked_for_once_and_a_failure_leaves_them_unjudged():
    items = make_cmp().items()
    have = [{"id": 1, "wrong_side": "raw", "reason": "x"}]
    ok = FakeClient(json.dumps([{"id": 2, "wrong_side": "engine", "reason": "y"}, {"id": 3, "wrong_side": "unclear", "reason": "z"}]))
    decisions, left = complete_decisions(ok, items, have, "ctx", "low", Tally())
    assert len(decisions) == 3 and left == [] and ok.calls == 1
    bad = FakeClient(boom=True)
    decisions, left = complete_decisions(bad, items, have, "ctx", "low", Tally())
    assert len(decisions) == 1 and [i["id"] for i in left] == [2, 3]
    full = FakeClient("unused")
    complete_decisions(full, items, [{"id": n, "wrong_side": "raw"} for n in (1, 2, 3)], "ctx", "low", Tally())
    assert full.calls == 0                                          # nothing missing: no extra call


# ---------------------------------------------------------------- B4
def test_b4_debug_dump_only_with_the_flag_and_in_chunks(monkeypatch):
    out = []
    monkeypatch.delenv("DEBUG_TRACE", raising=False)
    debug_dump(out.append, "t", "x" * 100)
    assert out == []
    monkeypatch.setenv("DEBUG_TRACE", "1")
    debug_dump(out.append, "t", "x" * 100, chunk=40)
    assert len(out) == 3 and out[0].startswith("[DEBUG t 1/3]")


# ---------------------------------------------------------------- pipeline: B2 follow-up and B3 second round
from test_remote_serve import R, ScriptedClient, VERIFIER, length_row, run_session, tables   # noqa: E402
import serve                                                                                 # noqa: E402


def _scenario(tmp_path, monkeypatch, repair, rounds):
    work = tmp_path / "container_app"
    work.mkdir()
    report = work / "out" / "report.txt"
    brief = work / "brief.txt"
    brief.write_text("Beam length must be 2.5 m, depth 4 m. Put the result in out/report.txt")
    src = {"source_file": str(brief), "location": "line 1"}
    depth = lambda v, **kw: {"quantity": "beam depth", "value": v, "unit": "m", **kw}      # noqa: E731
    plan = {"requirements": ["report"], "input_files": [{"path": str(brief), "holds": "the brief"}],
            "deliverables": [str(report)], "steps": ["Read the brief and write the report."]}
    client = ScriptedClient(
        plan=[R(json.dumps(plan))],
        engine=[R(tables([length_row(2.5, **src), depth(4.0, **src)], [length_row(2.5, basis="hand"), depth(4.0, basis="hand")]))],
        checklist=[R(json.dumps({"items": [{"id": "C1", "text": "length is 2.5 m", "hard": True, "verifier": VERIFIER,
                                            "quantities": ["beam length"]}]}))],
        raw=[R(calls=[("write_file", {"path": str(report), "content": "length=1.0 depth=1.0"})]),
             R(tables([length_row(2.5, **src), depth(4.0, **src)], [length_row(1.0, basis="hand"), depth(1.0, basis="hand")]))],
        repair=repair(report, src, depth))
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setenv("PLE_MODE", "full")
    monkeypatch.setenv("PLE_REPAIR_ROUNDS", str(rounds))
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: (setattr(client, "on_usage", remote.usage), client)[1])
    seen = asyncio.run(run_session("Do the beam task. Read brief.txt.", str(work)))
    assert seen["error"] is None and seen["done"], seen
    return seen["done"], client, report


def test_b2_skipped_verdicts_are_requested_and_then_counted(tmp_path, monkeypatch):
    def repair(report, src, depth):
        return [R(calls=[("write_file", {"path": str(report), "content": "length=2.5 depth=4"})]),
                R(tables([length_row(2.5, **src), depth(4.0, **src)], [length_row(2.5, basis="hand"), depth(4.0, basis="hand")],
                         decisions=[{"id": 1, "quantity": "beam length", "wrong_side": "raw", "reason": "brief"}])),   # #2 skipped
                R(json.dumps([{"id": 2, "wrong_side": "raw", "reason": "brief says 4 m"}]))]
    done, client, report = _scenario(tmp_path, monkeypatch, repair, rounds=1)
    assert "judged 2" in done and "RAW wrong 2" in done and "NO verdict" not in done
    assert client.roles().count("repair") == 3


def test_b2_verdicts_that_never_arrive_are_listed_in_the_final_message(tmp_path, monkeypatch):
    def repair(report, src, depth):
        return [R(calls=[("write_file", {"path": str(report), "content": "length=2.5 depth=4"})]),
                R(tables([length_row(2.5, **src), depth(4.0, **src)], [length_row(2.5, basis="hand"), depth(4.0, basis="hand")],
                         decisions=[])),
                R("sorry, no")]
    done, _, _ = _scenario(tmp_path, monkeypatch, repair, rounds=1)
    assert "2 differences have NO verdict" in done


def test_b3_a_second_round_runs_while_it_makes_progress(tmp_path, monkeypatch):
    def repair(report, src, depth):
        dec = lambda n, q: {"id": n, "quantity": q, "wrong_side": "raw", "reason": "brief"}       # noqa: E731
        return [R(calls=[("write_file", {"path": str(report), "content": "length=2.5 depth=1.0"})]),
                R(tables([length_row(2.5, **src), depth(4.0, **src)], [length_row(2.5, basis="hand"), depth(1.0, basis="hand")],
                         decisions=[dec(1, "beam length"), dec(2, "beam depth")])),
                R(calls=[("write_file", {"path": str(report), "content": "length=2.5 depth=4"})]),
                R(tables([length_row(2.5, **src), depth(4.0, **src)], [length_row(2.5, basis="hand"), depth(4.0, basis="hand")],
                         decisions=[dec(1, "beam depth")]))]
    src = {"source_file": "x", "location": "line 1"}
    done, client, report = _scenario(tmp_path, monkeypatch, repair, rounds=2)
    assert client.roles().count("repair") == 4 and report.read_text() == "length=2.5 depth=4"
    assert "in 2 rounds" in done and "still differ" not in done


def test_b3_the_second_round_is_not_started_when_the_first_fixed_everything(tmp_path, monkeypatch):
    def repair(report, src, depth):
        return [R(calls=[("write_file", {"path": str(report), "content": "length=2.5 depth=4"})]),
                R(tables([length_row(2.5, **src), depth(4.0, **src)], [length_row(2.5, basis="hand"), depth(4.0, basis="hand")],
                         decisions=[{"id": 1, "wrong_side": "raw"}, {"id": 2, "wrong_side": "raw"}]))]
    done, client, _ = _scenario(tmp_path, monkeypatch, repair, rounds=2)
    assert client.roles().count("repair") == 2 and "RAW repaired once" in done


# ---------------------------------------------------------------- B5
def test_b5_presubmit_accepts_the_repo_submission_and_rejects_debug_setups():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import presubmit
    repo = (Path(__file__).resolve().parents[1] / "submission.yaml").read_text()
    assert presubmit.check(repo) == []
    bad = ("name: x\nmodel_api: gemini/gemini-3.5-flash-lite   # local\nmodel_base_url: http://x/v1\nserve: python serve.py\n"
           "env:\n  DEBUG_TRACE: \"1\"\n  DEBUG_FALLBACK_MODELS: \"a,b\"\n  PLE_MODE: \"alone\"\n  REASONING_EFFORT: \"high\"\n")
    found = " | ".join(presubmit.check(bad))
    for needle in ("google-cloud/<id>", "model_base_url", "DEBUG_TRACE", "DEBUG_FALLBACK_MODELS", "PLE_MODE"):
        assert needle in found


# ---------------------------------------------------------------- B6, B7, B12
import subprocess                                                                      # noqa: E402
from ple_harness.entry import probe_modules                                            # noqa: E402
from ple_harness.remote import RemoteToolbox                                           # noqa: E402
from ple_harness.tools import TOOL_SPECS, arg_error                                    # noqa: E402


class LocalRemote:
    """A Remote whose 'container' is this machine, in a temp folder."""
    fatal = (KeyboardInterrupt,)
    has_mcp = False

    def __init__(self, workdir):
        self.workdir = str(workdir)

    def abspath(self, p):
        return p if p.startswith("/") else f"{self.workdir}/{p}"

    def exec(self, command, timeout=120):
        r = subprocess.run(["bash", "-c", command], cwd=self.workdir, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout + r.stderr, False

    def read(self, path):
        return Path(self.abspath(path)).read_bytes()


def test_b6_probe_lists_installed_and_missing_modules(tmp_path):
    line = probe_modules(LocalRemote(tmp_path), names=("json_is_stdlib_not_a_module_zzz", "os", "sys"))
    assert "installed: os, sys" in line and "NOT installed: json_is_stdlib_not_a_module_zzz" in line


def test_b6_probe_gives_nothing_when_python_is_missing(tmp_path):
    class NoPython(LocalRemote):
        def exec(self, command, timeout=120):
            return 127, "", False
    assert probe_modules(NoPython(tmp_path)) == ""


def test_b7_wrong_arguments_name_the_expected_ones_and_give_an_example():
    msg = arg_error("write_file", TOOL_SPECS, {"content": "x"}, TypeError("_write() missing 1 required positional argument: 'path'"))
    assert "Missing: path" in msg and "Example:" in msg and '"path"' in msg and "content (required)" in msg
    wrong = arg_error("write_file", TOOL_SPECS, {"file": "a", "content": "x"}, TypeError("unexpected"))
    assert "Not accepted: file" in wrong
    inside = arg_error("write_file", TOOL_SPECS, {"path": "a", "content": "x"}, TypeError("can only concatenate str"))
    assert inside.startswith("ERROR: write_file failed: can only concatenate")     # a real bug in the tool keeps its text


def test_b7_the_remote_toolbox_uses_it(tmp_path):
    tb = RemoteToolbox(LocalRemote(tmp_path), None)
    assert "Missing: path" in tb.run("write_file", {"content": "hello"})


def test_b12_a_misspelled_path_lists_the_real_files(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "Federated_model.ifc").write_text("ISO-10303-21;")

    class Missing(LocalRemote):
        def read(self, path):
            return Path(self.abspath(path)).read_bytes()      # raises FileNotFoundError like a failed read
    msg = RemoteToolbox(Missing(tmp_path), None).run("read_file", {"path": "models/Federatd_model.ifc"})
    assert "Federated_model.ifc" in msg and "similar name" in msg
    nothing = RemoteToolbox(Missing(tmp_path), None).run("read_file", {"path": "zzzzzzzz.txt"})
    assert nothing.startswith("ERROR: FileNotFoundError")


# ---------------------------------------------------------------- B11
from ple_harness.grade import SideGrade, mark_unsupported                                # noqa: E402


def test_b11_an_assertion_with_no_computation_is_flagged_inside_the_grade():
    rows = [Row(quantity="register precision", value=1.0, unit="", basis="all rows cite valid documents"),
            Row(quantity="max moment", value=12.5, unit="kN*m", basis="hand: w*L^2/8"),
            Row(quantity="cost", value=3.0, unit="", basis="")]
    g = mark_unsupported(SideGrade("raw"), rows, [], None)
    assert [a.split(" =")[0] for a in g.assertions] == ["register precision", "cost"]
    assert len(g.unsupported) == 3                          # no engine answer: nothing is cross-checked
    text = g.render()
    assert "only asserts" in text and "register precision" in text and "no calculator or passing verifier" in text


def test_b11_nothing_is_flagged_for_results_the_engine_confirmed_with_a_calculator():
    from ple_harness.engines import REGISTRY
    calc = next(iter(REGISTRY))
    e = [Row(quantity="q", value=1.0, unit="", basis=calc)]
    r = [Row(quantity="q", value=1.0, unit="", basis="hand: 1*1")]
    cmp = compare_tables([], e, [], r)
    g = mark_unsupported(SideGrade("raw"), r, e, cmp)
    assert g.unsupported == [] and g.assertions == []


# ---------------------------------------------------------------- B10: the planner's register
from ple_harness.plan import parse_plan                                                  # noqa: E402

TASK = ("Deliver exactly these files. design_basis.md must state the governing wind speed. "
        "lateral_schedule.xlsx must list every collector with its capacity.")


def reg_plan(register, steps=("read the inputs", "write the files"), deliverables=("/app/out/design_basis.md", "/app/out/lateral_schedule.xlsx")):
    return json.dumps({"steps": list(steps), "deliverables": list(deliverables), "register": register})


def test_b10_register_items_carry_the_original_words_and_guidance_into_their_step():
    plan = parse_plan(reg_plan([
        {"id": "R1", "original": "design_basis.md must state the governing wind speed", "file": "/app/out/design_basis.md", "step": 2,
         "details": "Read the speed from the wind criteria table, not the summary; convert mph to m/s once; cite clause and page."},
        {"id": "R2", "original": "must list every collector", "file": "/app/out/lateral_schedule.xlsx", "step": 2,
         "details": "Build the sheet with openpyxl; one row per collector line from the plan sheet."}]), TASK)
    assert [i.verified for i in plan.register] == [True, True]
    first, second = plan.work_steps()
    assert "REGISTER" not in first and "REGISTER ITEMS FOR THIS STEP" in second
    assert 'task says: "design_basis.md must state the governing wind speed"' in second and "guidance: Read the speed" in second
    assert "[R1] step 2" in plan.brief() and "[R2] step 2" in plan.brief()


def test_b10_a_quote_not_in_the_task_is_marked_as_the_planners_wording():
    plan = parse_plan(reg_plan([{"id": "R1", "original": "report the wind speed", "step": 1, "details": "x"}]), TASK)
    assert plan.register[0].verified is False
    assert "not found verbatim" in plan.work_steps()[0]


def test_b10_unassigned_items_go_to_the_last_step_and_a_file_without_an_item_is_added():
    plan = parse_plan(reg_plan([{"id": "R1", "original": "every collector", "details": "d"},          # no step
                                {"id": "R1", "original": "wind speed", "step": 99, "details": "e"},    # duplicate id, bad step
                                {"id": "", "details": "", "original": ""}]), TASK)                    # empty: dropped
    assert [i.step for i in plan.register[:2]] == [2, 2] and plan.register[0].id != plan.register[1].id
    added = [i for i in plan.register if i.file == "/app/out/design_basis.md"]
    assert len(added) == 1 and added[0].step == 2 and "Produce this deliverable" in added[0].details
    assert len(plan.register) == 4                          # two real items + one added per deliverable file (2)


def test_b10_without_a_register_the_steps_are_unchanged():
    plan = parse_plan(json.dumps({"steps": ["a", "b"]}), TASK)
    assert plan.register == [] and plan.work_steps() == ["a", "b"] and "Register" not in plan.brief()


def test_b10_the_worker_prompt_contains_the_original_task_and_the_register_items(tmp_path, monkeypatch):
    work = tmp_path / "container_app"
    work.mkdir()
    report = work / "out" / "report.txt"
    task = "Do the beam task. The report.txt must state the beam length, which the brief gives."
    plan = {"deliverables": [str(report)], "steps": ["write the report"],
            "register": [{"id": "R1", "original": "must state the beam length", "file": str(report), "step": 1,
                          "details": "Read the length from brief.txt line 1 and write it with its unit."}]}
    client = ScriptedClient(plan=[R(json.dumps(plan))], raw=[R(calls=[("write_file", {"path": str(report), "content": "length=2.5"})]),
                                                             R(tables(note="done"))])
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setenv("PLE_MODE", "plan")
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: (setattr(client, "on_usage", remote.usage), client)[1])
    seen = asyncio.run(run_session(task, str(work)))
    assert seen["error"] is None, seen
    first_raw = next(c["first"] for c in client.calls if c["role"] == "raw")
    assert task in first_raw                                                         # the whole original task, in every step
    assert "REGISTER ITEMS FOR THIS STEP" in first_raw
    assert 'task says: "must state the beam length"' in first_raw and "guidance: Read the length from brief.txt" in first_raw


# ---------------------------------------------------------------- B13 / P3: failure entries, helper push
def test_b13_new_failure_entries_are_found_for_the_steps_they_are_about():
    from ple_harness.failures import CAD, GENERAL, retrieve
    ids = [f.id for f in GENERAL + CAD]
    assert len(ids) == len(set(ids))
    assert "G-guessed" in [f.id for f in retrieve("Read the IFC model and the scan and measure the footprint and parapet height")]
    assert "C-ezdxf" in [f.id for f in retrieve("Write the DXF layout with text labels on layers")]
    assert "G-placeholder" in [f.id for f in retrieve("Write calculations.pdf and design_basis.md reports")]
    assert "set_placement" in next(f for f in CAD if f.id == "C-ezdxf").text


def test_p1_the_helper_module_is_copied_into_the_container_and_imports_there(tmp_path):
    from ple_harness.entry import HELPERS_PATH, push_helpers

    class Box(LocalRemote):
        def write(self, path, data):
            Path(path.replace("/tmp/", str(tmp_path) + "/")).write_text(data)
            return len(data)
    note = push_helpers(Box(tmp_path))
    assert "ple_helpers" in note and "never guess a dimension" in note
    out = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(tmp_path)!r}); import ple_helpers as h; "
                          "print(callable(h.ifc_summary), callable(h.write_dxf))"], capture_output=True, text=True)
    assert out.stdout.strip() == "True True", out.stderr

    class Broken(LocalRemote):
        def write(self, path, data):
            raise OSError("read-only")
    assert push_helpers(Broken(tmp_path)) == ""


def test_the_calculators_are_copied_into_the_container_and_work_in_a_script(tmp_path):
    from ple_harness.entry import push_engines

    class Box(LocalRemote):
        def write(self, path, data):
            dest = Path(path.replace("/tmp/", str(tmp_path) + "/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(data)
            return len(data)
    note = push_engines(Box(tmp_path))
    assert "ple_engines" in note and "formulas only" in note
    code = ("import sys; sys.path.insert(0, %r); from ple_engines import value, call, REGISTRY\n"
            "print(round(value('three_phase_current', p_w=75000, v_ll=400, pf=0.85, eff=0.92), 2), len(REGISTRY) > 100)\n"
            "print(sum(value('euler_buckling', e_pa=200e9, i_m4=5e-6, length_m=l, k=1.0) > 0 for l in (3, 4, 5)))") % str(tmp_path)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(tmp_path))
    assert out.stdout.split() == ["138.43", "True", "3"], out.stderr

    class Broken(LocalRemote):
        def write(self, path, data):
            raise OSError("read-only")
    assert push_engines(Broken(tmp_path)) == ""
