# PLE harness core

Model-agnostic verification layer and controller for the PLE agent-harness entry (see PLE_HARNESS_PLAN.md).

| Plan tier | Module |
|---|---|
| 1: params, linters, units, pain meter, regression guard | params, lint, physics, painmeter, controller (full suite every step) |
| 2: check framework, calibration, cross-check, dependency graph, assumptions | checks, physics, generators, assumptions |
| 2: checklist-first Tester, executable verifiers | tester, instructions |
| 3: controller, ledger, budget, stuck, best-state snapshot, effort routing, cache-friendly context | controller, ledger, config, prompt |
| Writer on a real model (OpenAI / Anthropic / Gemini base URLs) | llm, tools, writer |
| 4: independent Auditor | auditor |
| Run pipeline | cli (`python -m ple_harness`) |

## Run

```
pip install -r requirements.txt            # pint, openpyxl
python -m ple_harness init-config --out config.json --provider anthropic --model <model>
# edit config.json: model, required_files, price_in_per_m / price_out_per_m, max_tokens
export ANTHROPIC_API_KEY=... ANTHROPIC_BASE_URL=...   # or OPENAI_* / GEMINI_*, or set base_url_env / api_key_env
python -m ple_harness run --task-dir path/to/task --workdir /tmp/work --config config.json
```

Flow: task files -> Tester (checklist + verifier scripts, from the spec only) -> Planner -> controller loop
(Writer step, full check suite, Auditor on unverified items). Checklist and plan are cached in `<workdir>/.ple/`,
so re-running resumes without paying for them again. Exit code: 0 clean, 2 stopped for another reason, 3 model access failed.

Tests: `pip install -r requirements-dev.txt && pytest`

## Not built (needs the starter kit / rules page / dev tasks)
- `submission.yaml`, `serve.py` / `harness.py`, kit check: the formats are not known yet
- Task-specific checks and generators; IFC/STEP/DXF linters (add only for types the 29 dev tasks use)
- Dev-set measurements: every feature still needs an ablation run before it ships
- Verified against the evaluator proxy: the request shapes follow each vendor's public API and are tested only against local
  fake servers. Env var names (`*_BASE_URL`, `*_API_KEY`), URL paths and how effort is passed (`effort_extra`) are assumptions.
- Plan updates during the run (plan paging is a static plan.md), idle loop, candidate tournament, cost-shrink pass, rendered views

## Design notes
- A verifier that crashes, times out or prints no verdict is *unverified* (goes to the Auditor), never a hard failure, so a Tester bug cannot block the Writer.
- The Auditor stops blocking after `max_audits` audits, and accepts if it cannot produce a parseable verdict.
- File tools cannot touch `.ple/`. `bash` is not a sandbox: run inside the evaluation container.

Licence: MIT. The assumption status rules are a Python reimplementation of ideas from Project-Infinite (AGPLv3); no code was copied.
