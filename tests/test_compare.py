"""Tables, the code-first comparison, failure retrieval and the worked-examples database."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ple_harness.compare import compare_tables, convert
from ple_harness.engines import REGISTRY, call, describe, search
from ple_harness.engines.examples import EXAMPLES
from ple_harness.failures import CAD, GENERAL, retrieve
from ple_harness.tables import Row, merge_rows, parse_rows, parse_step_reply, render_rows, results_json


# ------------------------------------------------------------------ tables
def test_parse_rows_is_tolerant_and_drops_unusable_rows():
    rows = parse_rows([{"name": "Span", "value": "6,000", "units": "mm", "file": "/a.pdf", "where": "p2"},
                       {"quantity": "x"}, {"quantity": "", "value": 1}, "junk", {"quantity": "ok", "value": "PASS"}])
    assert [r.quantity for r in rows] == ["Span", "ok"]
    assert rows[0].value == 6000.0 and rows[0].unit == "mm" and rows[0].source_file == "/a.pdf" and rows[0].location == "p2"
    assert rows[1].value == "PASS"


def test_step_reply_needs_the_json_tables():
    ins, res, note = parse_step_reply('text {"inputs": [{"quantity": "a", "value": 1, "unit": "m"}], "results": [], "note": "n"}')
    assert len(ins) == 1 and res == [] and note == "n"
    with pytest.raises(ValueError):
        parse_step_reply("I finished the step.")


def test_later_rows_replace_earlier_ones_with_the_same_name():
    old = [Row("Load", 1.0, "kN"), Row("span", 6.0, "m")]
    merged = merge_rows(old, [Row("load", 2.0, "kN")])
    assert {r.quantity: r.value for r in merged} == {"load": 2.0, "span": 6.0}
    assert "none yet" in render_rows([], True)
    assert results_json([Row("a b", 3.0, "m")]) == {"a b": {"value": 3.0, "unit": "m"}}


# ------------------------------------------------------------------ comparison
def test_units_are_converted_before_values_are_compared():
    assert convert(6000, "mm", "m") == pytest.approx(6.0)
    assert convert(1, "m", "kN") is None and convert(1, "m", "") is None
    e = [Row("span", 6.0, "m", "/f.pdf", "p1")]
    assert compare_tables(e, [], [Row("span", 6000.0, "mm", "/f.pdf", "p1")], []).agree        # same value, other unit


def test_a_value_outside_tolerance_is_a_difference_and_inside_is_not():
    e_res = [Row("feeder current", 138.43, "A")]
    close = compare_tables([], e_res, [], [Row("feeder current", 139.0, "A")])               # 0.4 % < 2 %
    far = compare_tables([], e_res, [], [Row("feeder current", 150.0, "A")])
    assert close.agree and not far.agree
    assert far.diffs[0].kind == "value" and far.diffs[0].table == "result" and "relative gap" in far.diffs[0].detail
    assert "Tolerance: inputs" in far.render() and "feeder current" in far.render()


def test_inputs_use_a_tighter_tolerance_than_results():
    same = [Row("v", 100.0, "m")]
    c = compare_tables(same, [], [Row("v", 101.0, "m")], [])        # 1 % > 0.1 % input tolerance
    assert not c.agree and c.diffs[0].table == "input"


def test_incompatible_units_and_text_values_are_reported():
    c = compare_tables([], [Row("x", 5.0, "m"), Row("verdict", "PASS", "")], [], [Row("x", 5.0, "kN"), Row("verdict", "FAIL", "")])
    kinds = {d.quantity: d.kind for d in c.diffs}
    assert kinds == {"x": "units", "verdict": "value"}


def test_rows_are_paired_by_name_then_location_then_word_overlap():
    e_in = [Row("Design Wind Speed", 115.0, "mph", "/spec.pdf", "page 3 table 1"), Row("roof height", 9.0, "m", "/dwg.dxf", "layer H"),
            Row("importance factor", 1.0, "", "/spec.pdf", "p5")]
    r_in = [Row("design wind speed", 115.0, "mph", "/spec.pdf", "p3"),                     # same name
            Row("eave height of roof", 9.0, "m", "/dwg.dxf", "Layer H"),                    # same file and location
            Row("risk importance factor", 1.0, "", "/other.pdf", "")]                       # word overlap 2/3
    c = compare_tables(e_in, [], r_in, [])
    assert c.matched == 3 and c.agree and not c.only_engine and not c.only_raw


def test_unpaired_results_are_a_disagreement_but_unpaired_inputs_are_only_listed():
    c = compare_tables([Row("a", 1.0, "m")], [Row("q", 5.0, "kN")], [], [])
    assert not c.agree and c.unmatched_results == 1 and "engine only" in c.render()
    only_inputs = compare_tables([Row("a", 1.0, "m")], [], [], [])
    assert only_inputs.agree and "engine only" in only_inputs.render()


def test_comparison_pairs_are_exposed_for_the_verified_check():
    c = compare_tables([], [Row("q", 5.0, "kN")], [], [Row("Q", 5.0, "kN")])
    assert [(t, e.quantity, r.quantity) for t, e, r in c.pairs] == [("result", "q", "Q")]


# ------------------------------------------------------------------ failure databases
def test_retrieval_returns_only_entries_that_match_the_step():
    wind = [f.id for f in retrieve("Compute the wind and seismic load combinations for the roof beam, factored")]
    assert "G-combo" in wind and not any(i.startswith("C-") for i in wind)
    cad = [f.id for f in retrieve("Check the clearance between the pipe and the duct and write the DXF with layers")]
    assert "C-clearance" in cad
    assert retrieve("Summarise the project") == []
    assert len(retrieve("load wind seismic combination factored dxf pipe clearance units", k=3)) <= 3


def test_failure_entries_are_unique_and_never_name_a_task():
    ids = [f.id for f in GENERAL + CAD]
    assert len(ids) == len(set(ids)) and all(f.text and f.tags for f in GENERAL + CAD)


# ------------------------------------------------------------------ worked examples
@pytest.mark.parametrize("example", [e for exs in EXAMPLES.values() for e in exs], ids=lambda e: e.calc)
def test_every_example_reproduces_its_expected_result(example):
    assert example.calc in REGISTRY
    res = call(example.calc, example.args)
    assert "error" not in res, res
    assert res["value"] == pytest.approx(example.expect, rel=example.rtol)
    assert res["unit"] == example.unit
    for key, want in example.outputs.items():
        got = res["outputs"][key]
        assert got == (pytest.approx(want, rel=max(example.rtol, 0.001)) if isinstance(want, float) else want), key


def test_examples_come_back_with_search_results_and_details():
    found = search("three phase motor current")
    assert "worked examples for the best matches" in found and 'args_json={"p_w": 75000' in found
    assert "worked example:" in describe("manning_full_pipe") and "watch:" in describe("manning_full_pipe")
    assert "worked example" not in describe("fault_current_point_to_point")     # no example yet: nothing invented


# ------------------------------------------------------------------ quotes, excerpts, plausibility flags, mismatch log
def _files(text):
    return lambda path: text.encode()


def test_quote_must_appear_in_cited_file():
    from ple_harness.critic import cited_value_issues
    from ple_harness.tables import Row
    src = "Design wind speed:   45 m/s\nExposure C"
    good = Row("design wind speed", 45.0, "m/s", "/t/spec.txt", "line 1", "", "wind speed: 45 m/s")
    bad = Row("design wind speed", 45.0, "m/s", "/t/spec.txt", "line 1", "", "basic wind speed 45 m/s")
    assert cited_value_issues([good], _files(src)) == []
    issues = cited_value_issues([bad], _files(src))
    assert len(issues) == 1


def test_excerpt_shows_text_around_each_citation():
    from ple_harness.critic import excerpt_around
    from ple_harness.tables import Row
    text = "Header. " * 20 + "Span length 7.5 m between supports. " + "Tail. " * 20
    ex = excerpt_around(Row("span", 7.5, "m", "/t/a.txt", "", "", "Span length 7.5 m"), _files(text))
    assert "Span length 7.5 m between supports" in ex
    assert "neither the quote nor the value" in excerpt_around(Row("span", 9.9, "m", "/t/a.txt"), _files(text))


def test_mismatch_log_and_excerpts(tmp_path):
    from ple_harness import entry
    from ple_harness.compare import compare_tables
    from ple_harness.tables import Row
    src = "Beam span 6.0 m. Load 12 kN/m."
    e = [Row("beam span", 6.0, "m", "/t/a.txt", "p1", "", "Beam span 6.0 m")]
    r = [Row("beam span", 6.6, "m", "/t/a.txt", "p1", "", "Beam span 6.0 m")]
    cmp = compare_tables(e, [], r, [])
    entry.log_input_mismatches(cmp, tmp_path)
    lines = (tmp_path / "input_mismatches.jsonl").read_text().splitlines()
    assert len(lines) == 1 and "beam span" in lines[0]
    assert "Beam span 6.0 m" in entry.input_diff_excerpts(cmp, _files(src))


def test_out_of_range_input_is_flagged_not_refused():
    from ple_harness.engines import core
    from ple_harness.engines.core import I
    assert I("eff", "num", "%", "d").range_warning(120.0)
    assert I("eff", "num", "%", "d").range_warning(80.0) is None
    assert I("x", "num", "m", "d", lo=0.0, hi=10.0).range_warning(11.0)
    assert core.call("unit_convert", {"value": 1.0, "from_unit": "m", "to_unit": "mm"})["value"] == 1000
