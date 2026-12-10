"""Method cards for the library: which calculators to use, in what order."""
from ..core import card

card("cad_revision_coordination", "cad", "Check a drawing or schedule revision",
     "A revised drawing set or schedule must be compared with the previous issue or coordinated across documents.",
     ["Extract both revisions as rows and run schedule_diff on the tag or mark column.",
      "Collect tags from drawings and schedule and run tag_crosscheck.",
      "For DXF files run dxf_diff, then confirm every difference was requested and every requested change appears."],
     ["schedule_diff", "tag_crosscheck", "dxf_diff"], ["a clean diff only covers what was extracted"],
     ("revision", "drawing", "coordination", "schedule"))
card("struct_connection_check", "structural", "Check a bolted steel connection",
     "A bolted shear or gusset connection must be verified.",
     ["Bolt forces: eccentric_bolt_group when the load line misses the bolt centroid.", "Bolt shear: bolt_shear_strength.",
      "Plate: bolt_bearing_tearout per bolt, then steel_block_shear.", "Apply the task's resistance factor and compare with capacity_margin."],
     ["eccentric_bolt_group", "bolt_shear_strength", "bolt_bearing_tearout", "steel_block_shear", "capacity_margin"],
     ["the library returns nominal strengths: apply phi or omega"], ("connection", "bolt", "gusset"))
card("civil_foundation_stress", "civil", "Footing stress and settlement",
     "Settlement or stress below a footing or pile must be checked.",
     ["Stress increase at depth: stress_2to1 or boussinesq_point_load.", "Existing stress: effective_stress.",
      "Settlement: consolidation_settlement or immediate_settlement.", "Deep option: pile_axial_capacity."],
     ["stress_2to1", "boussinesq_point_load", "effective_stress", "consolidation_settlement", "immediate_settlement",
      "pile_axial_capacity"], ["soil parameters come from the task's boring logs"], ("footing", "settlement", "pile"))
card("elec_short_circuit_per_unit", "electrical", "Fault level through a network (per unit)",
     "Several impedances in series between source and fault.",
     ["Put every impedance on one MVA base with per_unit_change_base.", "Add them to the fault point.",
      "Fault current: per_unit_fault.", "Compare with equipment rating using capacity_margin."],
     ["per_unit_change_base", "per_unit_fault", "capacity_margin"], ["include motor contribution if the task asks"],
     ("fault", "per unit", "short circuit"))
