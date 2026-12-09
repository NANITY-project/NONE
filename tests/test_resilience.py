"""503 back-off, Tester retries, and stub / placeholder detection."""
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from test_llm_stack import Fake
from ple_harness import entry
from ple_harness.checks import CheckContext
from ple_harness.llm import LLMClient, LLMError
from ple_harness.params import ParamStore
from ple_harness.stubs import check_no_stubs, scan_path, scan_text

OK = (200, {"content": [{"type": "text", "text": "ok"}], "usage": {}})
MSG = [{"role": "user", "content": "x"}]


def _client(f, sleeps, **kw):
    return LLMClient("anthropic", "m", f.url, "K", sleep=sleeps.append, **kw)


# ------------------------------------------------------------------ LLM back-off
def test_503_waits_longer_than_429():
    f = Fake([(503, {"error": "down"}), (503, {"error": "down"}), OK])
    s503 = []
    try:
        assert _client(f, s503).chat("S", MSG).text == "ok"
    finally:
        f.close()
    f = Fake([(429, {"error": "slow"}), (429, {"error": "slow"}), OK])
    s429 = []
    try:
        _client(f, s429).chat("S", MSG)
    finally:
        f.close()
    assert len(s503) == 2 and len(s429) == 2
    assert min(s503) >= 16 and sum(s503) > 2 * sum(s429) * 0.9   # 503 schedule 20,45 vs 429 schedule 5,15


def test_503_gives_up_only_after_the_long_schedule():
    f = Fake([(503, {"error": "down"})] * 20)
    sleeps = []
    try:
        with pytest.raises(LLMError, match="HTTP 503") as ei:
            _client(f, sleeps, overload_waits=(1, 2, 3)).chat("S", MSG)
        assert len(f.requests) == 4 and len(sleeps) == 3 and ei.value.transient
    finally:
        f.close()


def test_default_503_budget_is_over_ten_minutes():
    c = LLMClient("anthropic", "m", "http://x", "K")
    assert sum(c.overload_waits) >= 600 and len(c.overload_waits) > len(c.retry_waits) - 2


def test_400_is_not_retried_and_not_transient():
    f = Fake([(400, {"error": "bad"})])
    try:
        with pytest.raises(LLMError) as ei:
            _client(f, []).chat("S", MSG)
        assert len(f.requests) == 1 and not ei.value.transient
    finally:
        f.close()


# ------------------------------------------------------------------ planner retry
def test_plan_is_retried_then_succeeds(monkeypatch):
    calls, sleeps, logs = [], [], []

    def fake(*a, **k):
        calls.append(1)
        if len(calls) < 2:
            raise LLMError("request failed: HTTP 503", transient=True)
        return "PLAN"

    monkeypatch.setattr(entry, "run_planner", fake)
    got = entry.plan_with_retries(None, None, "task", "high", tally=None, log=logs.append, sleep=sleeps.append)
    assert got == "PLAN" and len(calls) == 2 and len(sleeps) == 1 and len(logs) == 1


def test_plan_gives_up_returns_none(monkeypatch):
    monkeypatch.setattr(entry, "run_planner", lambda *a, **k: (_ for _ in ()).throw(ValueError("empty")))
    assert entry.plan_with_retries(None, None, "t", "high", tally=None, sleep=lambda s: None, attempts=2) is None


def test_plan_does_not_wait_when_time_is_short(monkeypatch):
    monkeypatch.setattr(entry, "run_planner", lambda *a, **k: (_ for _ in ()).throw(LLMError("x")))
    sleeps = []
    assert entry.plan_with_retries(None, None, "t", "high", tally=None, sleep=sleeps.append, time_left=lambda: 100) is None
    assert sleeps == []


def test_unchecked_run_is_never_reported_as_cross_checked():
    msg = entry.compose_final("done", ["/a/b.md"], entry.Outcome(mode="alone"))
    assert "not independently checked" in msg and "agree" not in msg
    failed = entry.compose_final("done", [], entry.Outcome(mode="full"))
    assert "not independently checked" in failed
    unplanned = entry.compose_final("done", [], entry.Outcome(mode="full", plan_ok=False))
    assert "without a plan" in unplanned


# ------------------------------------------------------------------ stubs
DESIGN = "# Design Basis\n\n## Parameters\n\n| item | value | source |\n| --- | --- | --- |\n| Kzt | 1.19 | TS-2026-02 |\n\nProse...\n"
REAL = ("# Design Basis\n\n## Parameters\n\n| item | value |\n| --- | --- |\n| Kzt | 1.19 |\n\n"
        "Wind pressure follows ASCE 7 with the topographic factor from the survey, giving 29.4 psf at roof height.\n")


def test_prose_ellipsis_is_a_stub():
    assert any("Prose..." in f for f in scan_text("d.md", DESIGN, "md"))
    assert scan_text("d.md", REAL, "md") == []


@pytest.mark.parametrize("text", ["# T\n\n## A\n\n## B\n\nreal words real words real words real words\n",
                                  "# T\n\nTBD\n", "# Title only\n", "[...]\n", "Insert results here\nand more text text text text text text\n"])
def test_other_stub_shapes(text):
    assert scan_text("d.md", text, "md")


def test_zip_members_and_empty_files_are_scanned(tmp_path):
    z = tmp_path / "submission.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("design_basis.md", DESIGN)
        zf.writestr("calc.json", json.dumps({"q": 29.4}))
        zf.writestr("empty.csv", "")
    f = scan_path(z, "submission.zip")
    assert any("design_basis.md" in x for x in f) and any("empty.csv" in x for x in f)
    assert not any("calc.json" in x for x in f)
    (tmp_path / "e.md").write_text("")
    assert scan_path(tmp_path / "e.md", "e.md") == ["e.md: file is empty"]


def test_no_stubs_check(tmp_path):
    ctx = CheckContext(tmp_path, ParamStore(tmp_path / "params.json"))
    (tmp_path / "a.md").write_text(DESIGN)
    r = check_no_stubs(ctx, ["a.md"])
    assert not r.passed and "Prose..." in r.detail
    (tmp_path / "a.md").write_text(REAL)
    assert check_no_stubs(ctx, ["a.md"]).passed
    nothing = check_no_stubs(ctx, [])
    assert nothing.passed and not nothing.verified      # nothing scanned is never "verified clean"
