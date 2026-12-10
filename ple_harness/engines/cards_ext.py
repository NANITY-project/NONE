"""Method cards for the extended calculators. Like every card: they route, they never hold code-table values."""
from __future__ import annotations

from .core import card

card("lifecycle_cost_comparison", "general", "Compare equipment options by life-cycle cost",
     "Two or more options (chillers, cooling towers, pumps, transformers) must be ranked on cost over a study period.",
     ["Operating power per option: from the datasheet; convert efficiency figures with cop_convert so all options use one basis.",
      "Annual energy and cost: annual_energy_cost (hours, load factor and tariff from the task).",
      "Other recurring items: water for a cooling tower from cooling_tower_performance (make-up) times the water price; maintenance from the task.",
      "Life-cycle cost: life_cycle_cost with the task's study period, discount rate, escalation, replacements and salvage.",
      "Rank by the lowest total; check that every option also passes its hard constraints (capacity_margin) before ranking."],
     ["cop_convert", "annual_energy_cost", "cooling_tower_performance", "life_cycle_cost", "capacity_margin"],
     ["real and nominal rates must not be mixed", "the same study period and timing convention for every option",
      "an option that fails a hard constraint is out, however cheap"],
     ("life cycle", "lcc", "present value", "cooling tower", "chiller", "selection", "payback"))

card("mech_pressure_equipment_thickness", "mechanical", "Review wall thickness of tanks, vessels and pipes",
     "A tank shell, pressure vessel or pipe wall thickness must be checked or selected against the design pressure or liquid head.",
     ["Atmospheric storage tank, course by course: tank_shell_thickness_api650 at the liquid level above the bottom of each course.",
      "Pressure vessel shell: pressure_vessel_shell_thickness for hoop AND longitudinal (cylinder) and take the larger; add the corrosion allowance.",
      "Pipe or header: pipe_wall_thickness_b31_3, then pick the next available wall at or above the nominal result.",
      "Compare provided thickness with required using capacity_margin (capacity = provided, demand = required)."],
     ["tank_shell_thickness_api650", "pressure_vessel_shell_thickness", "pipe_wall_thickness_b31_3", "capacity_margin"],
     ["allowable stresses, joint efficiencies and specific gravity come from the task, not memory",
      "the thickness is measured in the corroded condition for the stress check",
      "use the code edition the task names; thin-wall formulas have validity limits that come back as warnings"],
     ("tank", "vessel", "pipe", "wall thickness", "shell", "api 650", "asme", "b31.3"))

card("mech_pump_selection", "mechanical", "Check a pump against its system",
     "A pump must deliver a required flow through a piping system within allowed head, power and flow ranges.",
     ["System friction: pipe_pressure_drop (Darcy-Weisbach) or hazen_williams_headloss for water mains and sprinkler piping.",
      "System curve: system_curve_from_point from the dynamic head at the design flow; add the static head.",
      "Pump curve: poly_fit_quadratic through three datasheet points gives the coefficients a0, a1, a2.",
      "Duty point: pump_operating_point; check it against the allowed flow range and the required flow.",
      "Power: pump_power at the duty point's flow and head with the efficiency read at that flow; check NPSH with npsh_available."],
     ["pipe_pressure_drop", "hazen_williams_headloss", "system_curve_from_point", "poly_fit_quadratic", "pump_operating_point",
      "pump_power", "npsh_available"],
     ["read efficiency at the duty flow, not at the best-efficiency point", "parallel pumps add flows at equal head"],
     ("pump", "operating point", "system curve", "npsh", "head", "flow limit"))

card("civil_roadway_geometry", "civil", "Roadway and access-road alignment checks",
     "An access road or ramp must meet sight distance, curve radius and profile (K value, grade) criteria.",
     ["Stopping sight distance for the design speed and grade: stopping_sight_distance.",
      "Minimum radius for the speed with the task's e and f: min_curve_radius; curve elements: horizontal_curve.",
      "Profile: vertical_curve gives elevations, K = L/|A| and the low or high point; compare K with the task's minimum for the speed.",
      "Grades along the alignment: slope_and_invert; drainage low points from the vertical_curve turning point."],
     ["stopping_sight_distance", "min_curve_radius", "horizontal_curve", "vertical_curve", "slope_and_invert"],
     ["design speed, e, f, K limits and maximum grades come from the task's criteria", "keep stations and elevations in one length unit"],
     ("road", "access road", "curve", "sight distance", "profile", "ramp", "grade", "alignment"))

card("civil_detention_sizing", "civil", "Size a detention pond and its outlet",
     "Post-development runoff must be held to the pre-development rate by a pond with a controlled outlet.",
     ["Allowable release: rational_method for the pre-development catchment (kirpich_tc for tc unless the task names another method).",
      "Required storage: detention_storage_rational with the post-development C and the task's IDF coefficients (or SCS runoff for a hydrograph method).",
      "Pond geometry: stage_storage_volume from the contour areas up to the overflow elevation; compare with required storage via capacity_margin.",
      "Outlet: orifice_flow for the low-flow orifice, weir_rect for the emergency overflow.",
      "Channel and spillway lining: channel_shear_stress against permissible shear."],
     ["rational_method", "kirpich_tc", "detention_storage_rational", "scs_runoff", "stage_storage_volume", "capacity_margin",
      "orifice_flow", "weir_rect", "channel_shear_stress"],
     ["IDF coefficients and the design storm come from the task; keep rain units (mm/h or in/h) consistent with units = si or ip",
      "the modified rational method over-sizes storage versus hydrograph routing; use the method the task requires"],
     ("detention", "pond", "stormwater", "outlet", "release rate", "volume", "stage storage"))

card("struct_roof_snow_drift", "structural", "Roof snow with drifts at steps and parapets",
     "A roof has a higher roof, parapet or rooftop equipment that causes drift loading on the lower roof.",
     ["Balanced load: snow_flat_roof with the task's Ce, Ct, Is and ground snow load.",
      "Drift: snow_drift for the leeward case and again for the windward case (use each side's fetch); take the larger.",
      "Combine: balanced + drift on the loaded strip; combinations with asce7_load_combinations (snow as S).",
      "Member effect: tributary_line_load and beam_formulas for joists or deck on the drift strip."],
     ["snow_flat_roof", "snow_drift", "asce7_load_combinations", "tributary_line_load", "beam_formulas"],
     ["drift width limits the loaded strip: loads taper to the balanced value across the width", "check the task's ASCE 7 edition for the drift formula"],
     ("snow", "drift", "parapet", "roof step", "snow load"))

card("struct_deck_diaphragm", "structural", "Roof deck diaphragm: forces, shear and deflection",
     "A steel-deck roof diaphragm carries wind or seismic load to walls or braced frames.",
     ["Lateral line load from the wind pressures: tributary_line_load and the task's wind chain (wind_kz, wind_velocity_pressure, wind_surface_pressure).",
      "Unit shear and chord force: diaphragm_shear_chord; compare the unit shear with the deck's allowable using capacity_margin.",
      "Deflection: diaphragm_deflection with the deck's G' from the catalogue entry that matches the gauge and fastening.",
      "Chords and collectors: size from the chord force with steel_tension or the task's member checks."],
     ["tributary_line_load", "wind_velocity_pressure", "diaphragm_shear_chord", "diaphragm_deflection", "capacity_margin", "steel_tension"],
     ["allowable shear and G' depend on the deck gauge, span and fastener pattern in the task's catalogue; apply the ASD safety factor the catalogue states",
      "openings and irregular geometry need the task's analysis method (e.g. a membrane model), not the beam analogy"],
     ("diaphragm", "roof deck", "shear", "wind", "chord", "deflection", "g prime"))

card("elec_raceway_and_backup", "electrical", "Raceways, UPS batteries and motor starting",
     "A design needs conduit or tray sizing, a UPS battery, a transformer size, or a motor-start check.",
     ["Conduit or duct: conduit_fill with the task's conductor diameters and the fill limit for the cable count.",
      "Cable tray: tray_width_required for the single-layer width rule; multi-layer fill follows the task's rule.",
      "Transformer or generator: kva_required, then pick the next standard size with select_from_table.",
      "UPS or DC battery: ups_battery_sizing with the task's efficiency, depth of discharge and aging factors.",
      "Motor start: motor_start_voltage_dip with the locked-rotor current and the available short-circuit kVA."],
     ["conduit_fill", "tray_width_required", "kva_required", "select_from_table", "ups_battery_sizing", "motor_start_voltage_dip"],
     ["fill limits and cable diameters come from the task's tables", "keep diameters and areas in one length unit"],
     ("conduit", "tray", "ups", "battery", "transformer", "motor start", "voltage dip", "raceway"))
