import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ple_harness.assumptions import Assumption, AssumptionStore, CONTRADICTED, UNVERIFIED, VERIFIED
from ple_harness.checks import CheckContext, CheckResult, Registry
from ple_harness.config import Config
from ple_harness.controller import AuditOutcome, Controller, StepOutput
from ple_harness.generators import GeneratorRegistry
from ple_harness.ledger import Budget, Ledger, StuckDetector
from ple_harness.lint import check_json_matches_params, check_stl, check_xlsx, stl_stats
from ple_harness.painmeter import measure, regressions
from ple_harness.params import ParamStore
from ple_harness.physics import calibrate, check_magnitudes, cross_check, limit_check, to_si
from ple_harness.prompt import Context


# ------------------------------------------------------------------ helpers
def write_box_stl(path: Path, x: float, y: float, z: float, open_face: bool = False) -> None:
    v = [(0, 0, 0), (x, 0, 0), (x, y, 0), (0, y, 0), (0, 0, z), (x, 0, z), (x, y, z), (0, y, z)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (1, 2, 6, 5), (3, 0, 4, 7)]  # outward
    tris = []
    for a, b, c, d in quads:
        tris += [(v[a], v[b], v[c]), (v[a], v[c], v[d])]
    if open_face:
        tris = tris[:-2]
    with path.open("wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(tris)))
        for t in tris:
            f.write(struct.pack("<3f", 0, 0, 0))
            for p in t:
                f.write(struct.pack("<3f", *p))
            f.write(b"\0\0")


# ------------------------------------------------------------------- params
def test_param_tracking_and_dependents(tmp_path):
    ps = ParamStore(tmp_path / "params.json")
    ps.set("beam.length", 2.0)
    ps.set("beam.load", 100.0)
    reg = Registry()
    reg.add("len_ok", lambda c: CheckResult(passed=c.params.get("beam.length") > 1))
    reg.add("load_ok", lambda c: CheckResult(passed=c.params.get("beam.load") > 1))
    ctx = CheckContext(tmp_path, ps)
    reg.run(ctx)
    assert reg.dependents({"beam.length"}) == ["len_ok"]
    assert ParamStore(tmp_path / "params.json").get("beam.load") == 100.0  # persisted


# --------------------------------------------------------------------- STL
def test_stl_volume_and_watertight(tmp_path):
    write_box_stl(tmp_path / "a.stl", 2, 3, 4)
    s = stl_stats(tmp_path / "a.stl")
    assert s["watertight"] and s["volume"] == pytest.approx(24)
    assert sorted(s["bbox"]) == pytest.approx([2, 3, 4])


def test_stl_checks_against_params(tmp_path):
    write_box_stl(tmp_path / "a.stl", 2, 3, 4)
    ps = ParamStore(tmp_path / "p.json")
    ps.set("vol", 24.0)
    ps.set("dims", [2, 3, 4])
    ctx = CheckContext(tmp_path, ps)
    assert check_stl(ctx, "a.stl", volume_param="vol").passed
    ps.set("vol", 30.0)
    r = check_stl(ctx, "a.stl", volume_param="vol")
    assert not r.passed and "volume" in r.detail


def test_stl_open_mesh_and_missing(tmp_path):
    write_box_stl(tmp_path / "o.stl", 1, 1, 1, open_face=True)
    ctx = CheckContext(tmp_path, ParamStore(tmp_path / "p.json"))
    assert "watertight" in check_stl(ctx, "o.stl").detail
    assert not check_stl(ctx, "nope.stl").passed


def test_json_matches_params(tmp_path):
    ps = ParamStore(tmp_path / "p.json")
    ps.set("span", 5.0)
    (tmp_path / "out.json").write_text(json.dumps({"design": {"span": 5.0}}))
    ctx = CheckContext(tmp_path, ps)
    assert check_json_matches_params(ctx, "out.json", {"design.span": "span"}).passed
    (tmp_path / "out.json").write_text(json.dumps({"design": {"span": 50.0}}))
    assert not check_json_matches_params(ctx, "out.json", {"design.span": "span"}).passed


def test_xlsx_errors_and_hardcodes(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    ws["A1"] = 5
    ws["A2"] = "=A1*2"
    ws["A3"] = 99          # hardcoded where formula required
    wb.save(tmp_path / "t.xlsx")
    ctx = CheckContext(tmp_path, ParamStore(tmp_path / "p.json"))
    assert check_xlsx(ctx, "t.xlsx", [("S", "A2:A2")]).passed
    r = check_xlsx(ctx, "t.xlsx", [("S", "A2:A3")])
    assert not r.passed and "A3" in r.detail


# ------------------------------------------------------------------ physics
def test_units_and_magnitudes():
    assert to_si(1, "kN") == pytest.approx(1000)
    assert to_si(1, "inch") == pytest.approx(0.0254)
    assert check_magnitudes({"load": 5e3}, {"load": (1e2, 1e5)}).passed
    assert not check_magnitudes({"load": 5e6}, {"load": (1e2, 1e5)}).passed  # 1000x slip
    assert not check_magnitudes({}, {"load": (1, 2)}).passed


def test_calibration_cross_check_and_margin():
    def beam_deflection(P, L, E, I):          # simply supported, central point load
        return P * L**3 / (48 * E * I)
    good = [((1000, 2, 200e9, 1e-6), 1000 * 8 / (48 * 200e9 * 1e-6))]
    assert calibrate(beam_deflection, good).passed
    assert not calibrate(lambda *a: 2 * beam_deflection(*a), good).passed
    assert cross_check(1.00, 1.03).passed and not cross_check(1.00, 1.20).passed
    r = limit_check(demand=80, capacity=100)
    assert r.passed and r.margin == pytest.approx(0.25)
    assert not limit_check(120, 100).passed


# --------------------------------------------------------------- pain meter
def test_pain_meter_and_regressions():
    ok = CheckResult(name="a", passed=True, margin=0.5)
    thin = CheckResult(name="b", passed=True, margin=0.001)
    hard = CheckResult(name="c", passed=False, hard=True)
    soft = CheckResult(name="d", passed=False, hard=False)
    unv = CheckResult(name="e", passed=False, verified=False)
    rep = measure([ok, thin, hard, soft, unv])
    assert rep.score == pytest.approx(10 + 1 + 0.5)
    assert [r.name for r in rep.unverified] == ["e"] and not rep.clean
    assert regressions([ok, thin], [CheckResult(name="a", passed=False), thin]) == ["a"]


# ------------------------------------------------------------ ledger/budget
def test_ledger_dedup_and_persistence(tmp_path):
    L = Ledger(tmp_path / "l.txt")
    assert L.add("tried X") and not L.add("tried X")
    assert "tried X" in Ledger(tmp_path / "l.txt").render()


def test_budget_and_stuck():
    b = Budget(max_tokens=100, max_cost_usd=1, max_seconds=999, max_retries=2)
    assert b.exceeded() is None
    b.add(100, 0)
    assert "token" in b.exceeded()
    for _ in range(3):
        b.note_failure("c")
    assert b.capped("c")
    sd = StuckDetector(3)
    assert not sd.record("a", 5) and not sd.record("b", 4) and not sd.record("c", 3)
    sd2 = StuckDetector(3)
    sd2.record("x", 5); sd2.record("x", 4)
    assert sd2.record("x", 3)                       # same call 3x
    sd3 = StuckDetector(3)
    sd3.record("a", 5); sd3.record("b", 5)
    assert sd3.record("c", 5)                       # flat score


# -------------------------------------------------------------- assumptions
def test_assumption_status_rules(tmp_path):
    ps = ParamStore(tmp_path / "p.json")
    ps.set("E", 200e9)
    st = AssumptionStore(tmp_path / "a.json")
    st.add(Assumption("steel", "Use E=200GPa", check="mat", watch_params=["E"]), tmp_path, ps)
    assert st.items["steel"].status == UNVERIFIED
    st.refresh([], tmp_path, ps)
    assert st.items["steel"].status == UNVERIFIED          # absence of evidence never upgrades
    st.refresh([CheckResult(name="mat", passed=True)], tmp_path, ps)
    assert st.items["steel"].status == VERIFIED
    ps.set("E", 70e9)                                      # watched param moved
    st.refresh([], tmp_path, ps)
    assert st.items["steel"].status == UNVERIFIED
    st.refresh([CheckResult(name="mat", passed=False)], tmp_path, ps)
    assert st.items["steel"].status == CONTRADICTED
    assert AssumptionStore(tmp_path / "a.json").items["steel"].status == CONTRADICTED


# ------------------------------------------------------------------- prompt
def test_context_compaction_keeps_prefix_and_ledger():
    c = Context(prefix="SYS+SPEC")
    for i in range(6):
        c.append("user", f"m{i}")
    c.compact("summary", "TRIED AND FAILED:\n- x", keep_last=2)
    r = c.render()
    assert r[0]["content"] == "SYS+SPEC"
    assert "TRIED AND FAILED" in r[1]["content"] and len(r) == 4


# ------------------------------------------------------- controller (system)
class ScriptedWriter:
    """Fake model: each step runs a callable that edits files/params."""
    def __init__(self, steps):
        self.steps, self.i, self.inputs = steps, 0, []

    def step(self, inp):
        self.inputs.append(inp)
        fn = self.steps[min(self.i, len(self.steps) - 1)]
        self.i += 1
        return fn(inp)


def make_env(tmp_path, steps, **cfgkw):
    ps = ParamStore(tmp_path / "params.json")
    ps.set("w", 2.0)
    reg = Registry()
    reg.add("out_matches", lambda c: check_json_matches_params(c, "out.json", {"w": "w"}))
    gens = GeneratorRegistry()
    gens.add("make_out", lambda c: (c.path("out.json").write_text(json.dumps({"w": c.params.get("w")}))))
    cfg = Config(model="fake", required_files=["out.json"], max_retries=2, **cfgkw)
    writer = ScriptedWriter(steps)
    return Controller(tmp_path, cfg, ps, reg, writer, generators=gens), ps, writer, gens


def test_controller_converges_and_regenerates(tmp_path):
    def step1(inp):                      # writes a wrong file
        (tmp_path / "out.json").write_text(json.dumps({"w": 99}))
        return StepOutput(tokens=10, cost=0.01, tool_sig="write", notes="hardcoded w=99")

    def step2(inp):                      # fixes the *param*; controller regenerates the file
        assert any("FAIL out_matches" in m for m in inp.inbox)
        ctl_ps.set("w", 3.0)
        return StepOutput(tokens=10, cost=0.01, tool_sig="param", notes="set w=3")

    ctl, ctl_ps, writer, gens = make_env(tmp_path, [step1, step2])
    gens.deps["make_out"] = {"w"}        # dependency learned from an earlier generator run
    rep = ctl.run()
    assert rep["stop_reason"] == "clean" and rep["hard_fail"] == []
    assert json.loads((tmp_path / "out.json").read_text())["w"] == 3.0
    assert "hardcoded w=99" in ctl.ledger.render()


def test_controller_restores_best_state_on_failure(tmp_path):
    n = {"i": 0}

    def step(inp):
        n["i"] += 1
        # step 1: out.json correct, b.json missing (pain 10). Later steps: out.json wrong too (pain 20)
        w = 2.0 if n["i"] == 1 else 77.0
        (tmp_path / "out.json").write_text(json.dumps({"w": w}))
        return StepOutput(tool_sig=f"s{n['i']}", notes=f"try {n['i']}")

    ctl, ps, writer, gens = make_env(tmp_path, [step])
    ctl.registry.add("b_exists", lambda c: CheckResult(passed=c.path("b.json").exists(), detail="b.json missing"))
    rep = ctl.run()
    assert rep["stop_reason"] in ("retry_cap", "stuck")
    assert n["i"] >= 2
    assert json.loads((tmp_path / "out.json").read_text())["w"] == 2.0   # best state restored
    assert rep["hard_fail"] == ["b_exists"]


def test_controller_gives_up_but_keeps_best(tmp_path):
    n = {"i": 0}

    def step(inp):
        n["i"] += 1
        (tmp_path / "out.json").write_text(json.dumps({"w": 50 + n["i"]}))   # never right
        return StepOutput(tool_sig=f"s{n['i']}", notes=f"try {n['i']}")

    ctl, ps, writer, gens = make_env(tmp_path, [step])
    rep = ctl.run()
    assert rep["stop_reason"] in ("retry_cap", "stuck")
    assert (tmp_path / "out.json").exists()          # something gradable remains
    assert rep["hard_fail"] == ["out_matches"]


def test_model_cannot_end_run_by_claiming_done(tmp_path):
    def liar(inp):
        (tmp_path / "out.json").write_text(json.dumps({"w": 1}))
        return StepOutput(claims_done=True, tool_sig="x")

    ctl, ps, writer, gens = make_env(tmp_path, [liar])
    rep = ctl.run()
    assert rep["stop_reason"] != "clean"
    assert any("You said done" in m for i in writer.inputs for m in i.inbox)


def test_budget_stops_run(tmp_path):
    def burn(inp):
        (tmp_path / "out.json").write_text(json.dumps({"w": 1}))
        return StepOutput(tokens=10**9, tool_sig=f"{inp.iteration}")

    ctl, ps, writer, gens = make_env(tmp_path, [burn])
    assert "budget" in ctl.run()["stop_reason"]


def test_auditor_can_send_work_back(tmp_path):
    calls = {"n": 0}

    class A:
        def audit(self, items):
            calls["n"] += 1
            return AuditOutcome(passed=calls["n"] > 1, issues=["clause 4.2 not covered"])

    def step(inp):
        (tmp_path / "out.json").write_text(json.dumps({"w": 2.0}))
        return StepOutput(tool_sig=f"s{inp.iteration}")

    ctl, ps, writer, gens = make_env(tmp_path, [step])
    ctl.registry.add("needs_audit", lambda c: CheckResult(passed=False, verified=False, detail="no script"))
    ctl.auditor = A()
    rep = ctl.run()
    assert rep["stop_reason"] == "clean" and calls["n"] == 2
    assert "auditor: clause 4.2 not covered" in ctl.ledger.render()
    assert rep["unverified"] == ["needs_audit"]


def test_missing_required_file_is_hard_failure(tmp_path):
    ctl, ps, writer, gens = make_env(tmp_path, [lambda inp: StepOutput(tool_sig=str(inp.iteration))])
    ctl.registry.specs.clear()
    rep = ctl.run()
    assert "manifest" in rep["hard_fail"]
