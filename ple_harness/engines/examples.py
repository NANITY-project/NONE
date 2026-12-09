"""Worked examples for the calculators: a real situation, the exact call, the result, and the mistake it teaches.

They come back next to the engine search results and the calculator details, so the engine division learns the
right input names and units from a worked case instead of guessing them. A test runs every example through its
calculator and compares with the expected value, so an example can never drift away from the code.

Pure data: this module imports nothing from the engines, so `core` can use it lazily.
Add an example when a task shows a calculator being called with the wrong units or the wrong inputs.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Example:
    calc: str
    problem: str                 # the situation, in words
    args: dict                   # exactly what to pass to engine_call
    expect: float                # the calculator's main value for these inputs
    unit: str                    # its unit
    hand: str = ""               # the same number by hand, as an independent check
    watch: str = ""              # the input or unit mistake this example teaches
    outputs: dict = field(default_factory=dict)   # a few secondary results worth knowing
    rtol: float = 0.001          # how closely the test holds the calculator to `expect`

    def render(self) -> str:
        shown = f"{self.expect:.6g} {self.unit}".strip()
        lines = [f"worked example: {self.problem}",
                 f"  engine_call(name=\"{self.calc}\", args_json={json.dumps(self.args)}) -> {shown}"]
        if self.outputs:
            lines.append("  also returns: " + ", ".join(f"{k} = {v if not isinstance(v, float) else format(v, '.6g')}"
                                                         for k, v in self.outputs.items()))
        if self.hand:
            lines.append(f"  hand check: {self.hand}")
        if self.watch:
            lines.append(f"  watch: {self.watch}")
        return "\n".join(lines)


EXAMPLES: dict[str, list[Example]] = {}


def _add(*examples: Example) -> None:
    for e in examples:
        EXAMPLES.setdefault(e.calc, []).append(e)


_add(
    Example("three_phase_current",
            "A 75 kW pump motor on a 400 V three-phase supply runs at 0.85 power factor and 92 % efficiency. Line current?",
            {"p_w": 75000, "v_ll": 400, "pf": 0.85, "eff": 0.92}, 138.4312, "A",
            hand="I = P / (sqrt(3) x V x pf x eff) = 75000 / (1.732 x 400 x 0.85 x 0.92)",
            watch="p_w is in watts (75 kW is 75000), v_ll is line-to-line, pf and eff are fractions, not percent."),
    Example("voltage_drop_resistive",
            "A 90 A load is fed by 35 mm2 copper, 120 m one way, 400 V three-phase, conductor at 75 C. Voltage drop?",
            {"material": "cu", "area_mm2": 35, "length_m": 120, "current_a": 90, "v_nominal": 400, "phases": 3, "temp_c": 75},
            11.2064, "V", outputs={"percent": 2.8016}, rtol=0.005,
            hand="VD = sqrt(3) x I x R_one_way, R = resistivity(75 C) x L / A, about 0.0717 ohm",
            watch="length_m is the one-way run: the factor sqrt(3) (or 2 for single phase) covers the return path. "
                  "Above about 50 mm2 use voltage_drop_impedance."),
    Example("manning_full_pipe",
            "A 600 mm storm sewer at 0.5 % slope, n = 0.013, flowing full. Capacity?",
            {"d": 0.6, "n": 0.013, "slope": 0.005, "units": "si"}, 0.434172, "m3/s", outputs={"velocity": 1.535568},
            hand="Q = (1/n) A R^(2/3) S^(1/2), A = pi d^2 / 4, R = d / 4",
            watch="d is in metres (0.6, not 600) and slope is m/m (0.005, not 0.5). Partial flow needs manning_circular_depth."),
    Example("rational_method",
            "Peak runoff from a 2 ha car park, C = 0.7, design rainfall 100 mm/h.",
            {"c": 0.7, "i": 100, "area": 2, "units": "si"}, 0.388889, "m3/s",
            hand="Q = C i A / 360 = 0.7 x 100 x 2 / 360",
            watch="With units = si, area is in hectares and i in mm/h. A mixed catchment needs the area-weighted C first."),
    Example("kirpich_tc",
            "Time of concentration for an 800 m flow path at 2 % slope.",
            {"length": 800, "slope": 0.02, "units": "si"}, 15.1188, "min",
            hand="tc = 0.0195 x L^0.77 x S^-0.385 with L in m and tc in minutes",
            watch="slope is m/m (0.02). Use the method the task names; this is only one common option."),
    Example("unit_convert",
            "A pump data sheet gives 150 US gpm and the task wants litres per second.",
            {"value": 150, "from_unit": "gpm", "to_unit": "L/s"}, 9.46353, "L/s",
            hand="150 x 3.785412 L / 60 s",
            watch="gpm is the US gallon per minute. If the source may mean imperial gallons, say so and check."),
    Example("capacity_margin",
            "A member has a factored capacity of 110 kN against a factored demand of 85 kN.",
            {"demand": 85, "capacity": 110}, 0.294118, "-", outputs={"passed": True, "utilisation": 0.772727},
            hand="margin = capacity / demand - 1 = 110 / 85 - 1",
            watch="Demand and capacity must be in the same unit and on the same basis (both factored, or both allowable)."),
    Example("beam_formulas",
            "Simply supported steel beam, 6 m span, 5 kN/m uniform load, E = 200 GPa, I = 8.0e-5 m4.",
            {"case": "ss_udl", "load": 5000, "length_m": 6, "e_pa": 200e9, "i_m4": 8.0e-5}, 22500.0, "N m",
            outputs={"v_max_n": 15000.0, "deflection_m": 0.005273},
            hand="M = w L^2 / 8 = 5000 x 36 / 8; deflection = 5 w L^4 / (384 E I)",
            watch="load is in N/m (5000), E in Pa, I in m4. The moment comes back in N m, not kN m."),
    Example("wind_velocity_pressure",
            "Velocity pressure at roof height: V = 115 mph, Kz = 0.98, Kzt = 1.0, Kd = 0.85, Ke = 1.0.",
            {"v": 115, "kz": 0.98, "kzt": 1.0, "kd": 0.85, "ke": 1.0, "units": "ip"}, 28.202, "psf",
            hand="q = 0.00256 x Kz x Kzt x Kd x Ke x V^2",
            watch="Kz, Kzt and Kd come from the task's documents, not from memory. units = ip takes mph and gives psf."),
    Example("asce7_load_combinations",
            "Dead 10, live 8 and wind 6 (all in kN, same effect, same sign) on a member. Strength combinations?",
            {"method": "lrfd", "d": 10, "l": 8, "w": 6}, 26.0, "same as loads",
            outputs={"governing_max": "1.2D+1.0W+L+0.5Lr", "minimum": 9.0},
            hand="1.2 x 10 + 6 + 8 = 26 beats 1.2D + 1.6L = 24.8; the minimum is 0.9D = 9",
            watch="Pass load effects (moment, axial or shear) of one kind, with signs. Check the edition the task names."),
    Example("pump_power",
            "A pump delivers 0.05 m3/s of water against 30 m of head at 70 % overall efficiency. Shaft power?",
            {"flow_m3s": 0.05, "head_m": 30, "eff": 0.7, "rho": 1000}, 21014.25, "W", outputs={"hydraulic_w": 14709.975},
            hand="P = rho x g x Q x H / eff = 1000 x 9.80665 x 0.05 x 30 / 0.7",
            watch="Flow is in m3/s (50 L/s is 0.05) and the result is in W. Motor size needs the service factor from the task."),
    Example("flow_for_heat",
            "A chilled-water coil carries 50 kW with a 10 K temperature rise. Water flow?",
            {"q_w": 50000, "dt_k": 10}, 0.00119446, "m3/s",
            hand="V = Q / (rho x cp x dT) = 50000 / (1000 x 4186 x 10)",
            watch="q_w is in watts. The defaults are for water; for air pass rho about 1.2 and cp about 1006."),
    Example("rc_beam_flexure",
            "300 mm wide beam, effective depth 500 mm, 1200 mm2 of tension steel, fy = 420 MPa, f'c = 28 MPa.",
            {"as_mm2": 1200, "fy_mpa": 420, "fc_mpa": 28, "b_mm": 300, "d_mm": 500}, 210.7906, "kN m",
            outputs={"mn_knm": 234.2118, "a_mm": 70.5882},
            hand="a = As fy / (0.85 f'c b) = 70.6 mm; Mn = As fy (d - a/2) = 234.2 kN m; design = 0.9 x Mn",
            watch="All inputs in mm, mm2 and MPa. The value returned is the design strength (phi applied); Mn is in outputs. "
                  "Apply the task's minimum and maximum steel provisions yourself."),
    Example("dimension_check",
            "A flange outside diameter is drawn at 249.0 mm; the spec requires 250 mm with a tolerance of 0.5.",
            {"items": [["flange_od", 249.0, 250.0, 0.5]]}, 1.0, "same as items", outputs={"passed": False},
            hand="deviation = actual - required = 249.0 - 250.0 = -1.0, outside +-0.5",
            watch="The value is the largest absolute miss; the signed deviation is in the trace. No unit conversion is done."),
    Example("clearance_check",
            "Two equipment boxes (metres): one 1.2 x 0.8 x 2.0 at the origin, one 1.0 wide starting at x = 2.5. Required clearance 0.9 m.",
            {"box_a": [0, 0, 0, 1.2, 0.8, 2.0], "box_b": [2.5, 0, 0, 3.5, 0.8, 2.0], "required": 0.9}, 1.3, "same",
            outputs={"passed": True, "overlap": False},
            hand="gap along x = 2.5 - 1.2 = 1.3 m, which is at least 0.9 m",
            watch="Boxes are [xmin, ymin, zmin, xmax, ymax, zmax] in one unit. Clearance is surface to surface, not centre to centre."),
    Example("tolerance_stack",
            "A 100 mm opening holds a 40 mm part and a 30 mm part, each +-0.1; the opening is +-0.2. Gap must stay within 29.5 to 30.5.",
            {"items": [[100, 0.2, 0.2, 1], [40, 0.1, 0.1, -1], [30, 0.1, 0.1, -1]], "required_min": 29.5, "required_max": 30.5},
            30.0, "same as nominal", outputs={"worst_min": 29.6, "worst_max": 30.4, "rss_plus_minus": 0.244949},
            hand="gap = 100 - 40 - 30 = 30; worst case +-(0.2 + 0.1 + 0.1) = +-0.4; RSS = sqrt(0.04 + 0.01 + 0.01)",
            watch="Each item is [nominal, tol_plus, tol_minus, sign] with sign +1 for parts that add to the gap and -1 for parts that "
                  "take from it. Use worst case when the requirement is hard."),
)


def examples_for(name: str) -> list[Example]:
    return EXAMPLES.get(name, [])


def render_for(name: str, limit: int = 2) -> str:
    """Worked examples for one calculator, ready to append to its description; '' when there are none."""
    return "\n".join(e.render() for e in examples_for(name)[:limit])
