# PLE harness core

Model-agnostic verification layer and controller for the PLE agent-harness entry (see PLE_HARNESS_PLAN.md).

| Plan tier | Module |
|---|---|
| 1: params, linters, units, pain meter, regression guard | params, lint, physics, painmeter, controller (full suite every step) |
| 2: check framework, calibration, cross-check, dependency graph, assumptions | checks, physics, generators, assumptions |
| 3: controller, ledger, budget, stuck, best-state snapshot, effort routing, cache-friendly context | controller, ledger, config, prompt |

## Not built (needs the starter kit / rules page)
- A `Writer` that calls the evaluator proxy (implement `Writer.step`; everything else is plug-in)
- Checklist Tester and Auditor prompts (Tier 2 item 6, Tier 4 item 18)
- Task-specific checks and generators; IFC/STEP/DXF linters (add only for types the 29 dev tasks use)
- `submission.yaml`, `serve.py`, kit check
- Dev-set measurements: every feature still needs an ablation run before it ships

Run tests: `pip install pint openpyxl pytest && pytest`

Licence: MIT. The assumption status rules are a Python reimplementation of ideas from Project-Infinite (AGPLv3); no code was copied.
