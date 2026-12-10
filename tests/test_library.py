"""Design, controls, analysis and coordination calculators. Expected values are hand-worked."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ple_harness.engines import REGISTRY, call, search, value
from ple_harness.engines.examples import EXAMPLES

NEW = ["plane_stress", "shaft_diameter", "bolt_preload_torque", "bearing_l10_life", "helical_spring", "goodman_fatigue",
       "natural_frequency", "second_order_response", "routh_hurwitz", "truss_2d", "continuous_beam", "critical_path",
       "schedule_diff", "tag_crosscheck"]


@pytest.mark.parametrize("name", NEW)
def test_worked_example_runs(name):
    for e in EXAMPLES[name]:
        assert value(name, **e.args) == pytest.approx(e.expect, rel=e.rtol)


def test_continuous_beam_textbook_cases():
    r = call("continuous_beam", {"spans": [6, 6], "udl": [10, 10]})
    assert r["outputs"]["reactions"] == pytest.approx([22.5, 75, 22.5])
    assert r["outputs"]["span_max_moments"][0] == pytest.approx(9 * 10 * 36 / 128)
    fixed = call("continuous_beam", {"spans": [4], "udl": [0], "points": [[0, 2, 8]], "left": "fixed", "right": "fixed"})
    assert fixed["outputs"]["support_moments"] == pytest.approx([-4, -4])      # PL/8
    assert fixed["outputs"]["span_max_moments"] == pytest.approx([4])


def test_routh_cases():
    assert value("routh_hurwitz", coeffs=[1, 2, 3, 1]) == 0
    marginal = call("routh_hurwitz", {"coeffs": [1, 1, 1, 1]})                 # (s+1)(s^2+1)
    assert marginal["value"] == 0 and not marginal["outputs"]["stable"]


def test_bad_inputs_are_reported():
    assert "mechanism" in call("truss_2d", {"nodes": [[0, 0], [1, 0]], "members": [[0, 1]],
                                            "supports": [[0, 1, 1]], "loads": []})["error"]
    assert "cycle" in call("critical_path", {"activities": [["A", 1, ["B"]], ["B", 1, ["A"]]]})["error"]


def test_dxf_diff(tmp_path):
    def dxf(x):
        pairs = [0, "SECTION", 2, "ENTITIES", 0, "LINE", 8, "A", 10, 0, 20, 0, 11, x, 21, 0, 0, "ENDSEC", 0, "EOF"]
        p = tmp_path / f"{x}.dxf"
        p.write_text("\n".join(map(str, pairs)) + "\n")
        return str(p)

    assert value("dxf_diff", path_a=dxf(10), path_b=dxf(10)) == 0
    assert value("dxf_diff", path_a=dxf(10), path_b=dxf(12)) == 2


def test_plain_questions_find_them():
    assert "bearing_l10_life" in search("bearing life")
    assert "critical_path" in search("construction schedule critical path")
    assert "continuous_beam" in search("continuous beam support moment")


def test_every_library_calculator_has_a_worked_example():
    missing = [n for n, c in REGISTRY.items() if ".library." in c.fn.__module__ and n != "dxf_diff" and n not in EXAMPLES]
    assert not missing


def test_catalog_is_current():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from catalog import render
    assert (Path(__file__).resolve().parents[1] / "CALCULATORS.md").read_text() == render()
