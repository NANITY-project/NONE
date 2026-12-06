# PLE Harness: Build Plan

Entry for **Google - Agent Harness on Physical-Engineering's Last Exam** (Kaggle).
Deadline: **5 January 2027**. Plan written 6 December 2026, so about 4 weeks.

Source labels used below:
- **[verified]** seen on a primary page (Kaggle page, paper, Mercor, model vendor)
- **[secondary]** seen only in a third-party summary, so check the Kaggle rules page
- **[unknown]** not found, so find out before relying on it

---

## 1. Ground rules

| Item | Detail | Status |
|---|---|---|
| Task | Build an open-source agent harness, pair it with a Google-sponsored model | verified |
| Models | Google-sponsored only, injected through an evaluator proxy (OpenAI / Anthropic / Gemini base URLs). 11 models at last check, list can grow | verified |
| Benchmark | 85 long-horizon tasks: 29 public dev, 56 hidden test | secondary |
| Stage 1 | Kaggle Writeup, up to 2,000 words, 3 required figures, 100-point rubric, top 100 advance | secondary |
| Stage 2 | 3 runs on hidden tasks, 2 CPU / 4 GB container, 6 hours per task | secondary |
| Ranking | Score and cost together. Cost credit only after every hard constraint passes | verified (cost credit), secondary (Stage 2 detail) |
| Prize floor | Mean score of at least 0.138 | secondary |
| Submission files | `submission.yaml`, `serve.py` or `harness.py`, `artifacts/`, passing kit check | secondary |
| Licence | Apache 2.0 or MIT for code, CC BY 4.0 for the writeup | secondary |
| Team | Up to 5, one submission per team | secondary |
| Search | Probably none; assume a VM with the task files and tools only | unknown |
| Multiple models in one harness | Whether a harness may call a second (cheaper) model | unknown |

**Key facts from the paper and leaderboard** (verified): the model matters far more than the harness. The same model on different harnesses moves a median of about 3 points. The best agents meet most constraints but few items meet all of them. So the harness's job is to close the gap between "most constraints" and "all constraints", cheaply.

---

## 2. Model choice (decide with data, not assumptions)

Candidates, with what is known:

| Model | PLE leaderboard (native harness) | Token price per 1M in / out | Notes |
|---|---|---|---|
| Gemini 4 Neon | 0.507 | $3 / $15 | Added to the sponsored list after launch. Uses more tokens per task than Carbon; cached input discounted 95% |
| Claude Opus 5.5 | 0.483 | $4 / $20 | Official starter kit is built on it |
| Gemini 4 Carbon | 0.468 | $2 / $10 until 30 Nov, $4 / $20 from 1 Dec | |
| Gemini 4 Hydrogen | 0.401 | $1.50 / $7.50 | Cheapest Gemini 4 |
| Gemini 3.8 Flash | 0.275 | n/a | Cheap baseline |

Rules of thumb:
- Token price is not task cost. Artificial Analysis measured Neon at $6.44 per Intelligence Index task vs $6.05 for Opus 5.5 at xhigh, but $6.86 vs $12.61 on its coding-agent index. PLE cost per task has to be measured on the dev set.
- Effort level changes score, tokens and cost together.
- Build the harness **model-agnostic** (one config file: model, effort per phase, budgets). Run the dev set on Neon, Opus 5.5 and Hydrogen, then pick on score and cost together.

---

## 3. Architecture

```
spec + standards + task files
        |
        v
[1] Constraint extractor (Tester, fresh context)  -> checklist.json
        |
        v
[2] Planner -> plan.md (pass / fail branches, loaded on events)
        |
        v
[3] Writer loop  <---- inbox (failures, audits) ----+
        |                                           |
        v                                           |
  params.json -> generators -> deliverables         |
        |                                           |
        v                                           |
[4] Pain meter (deterministic) ---- fail ---------->+
        |
      pass
        v
[5] Auditor (fresh context, only on flagged / unverified items)
        |
        v
[6] Finaliser: manifest check, required files present, submit
```

Controller (not the model) owns: loop state, retry caps, token/time budget, stuck detection, ledger, re-running checks. The model never decides it is done; the pain meter and manifest do.

---

## 4. Features, in priority order

### Tier 1: build first (deterministic, nearly free)

1. **Single source of truth (`params.json`).** Every script that makes geometry, meshes, tables or text imports `params.json`. A check compares numbers in output files against the params. (Do not try to detect "magic numbers" in code; too many false positives. Compare outputs instead.)
2. **File linter on every write**, only for deliverable types the dev tasks use:
   - CAD (`.step`, `.stl`, `.dxf`): non-zero volume, solid count, bounding box, clearances
   - IFC: spatial hierarchy, property sets, clashes
   - Spreadsheets: error cells, hardcoded values where formulas are required
   - Scripts: run to completion and produce the expected files
3. **Unit and magnitude checks.** Use `pint` (or equivalent) for units. Tester writes order-of-magnitude bounds per quantity. Catches 1000x slips; it will not catch subtle errors.
4. **Pain meter.** Weighted score from all deterministic checks. Checks outrank model opinion. Hard constraints and soft ones tracked separately.
5. **Regression guard.** After any fix, re-run the entire suite, not just the failed check.

### Tier 2: the verification core

6. **Checklist-first Tester.** Separate context extracts every hard constraint from the spec and standards before any design. The Writer does not author this list.
7. **Executable verifiers per constraint.** Physics gets a calculation or simulation; code clauses get a lookup or rule check. Margins reported, not just pass/fail. Anything no script can check goes in an `unverified` bucket.
8. **Calibration before trust.** Every simulation first reproduces a known-answer case (textbook beam, hand-calculable circuit). If it fails, fix the simulation before touching the design.
9. **Two-method cross-check** where a closed form exists (analytic vs numerical). Agreement within tolerance gates "done" for that quantity. Skip when there is no closed form.
10. **Assumption dependency graph.** Assumptions live in `params.json`. Each check records which params it used. Changing a param re-runs dependent checks and regenerates dependent files automatically. (Idle-loop idea: when a belief changes, everything that relied on it updates.)

### Tier 3: control and cost

11. **Plan paging.** Plan written up front with pass / fail branches, updated in real time, loaded when a check passes or fails. Purpose: structure, early stop, lean context (not recall).
12. **Tried-approaches ledger.** Harness appends "tried X, failed because Y" on each failed check; re-injected after any compaction. Standing rule in the prompt: do not repeat a ledger entry.
13. **Budget controller.** Token, cost and wall-clock budget per task; retry cap per deliverable (start at 3); stop when pain meter is clean and Auditor passes.
14. **Stuck detection.** Same tool call repeated, or pain score flat for N iterations, triggers replan or Auditor.
15. **Always-have-a-submission invariant.** Write a valid, rough set of deliverables early, then improve. A timeout or crash still leaves something gradable.
16. **Effort routing.** Low effort for boilerplate, scripts and file plumbing; high effort for design decisions and constraint reasoning. Effort changes cost and score together, so tune per phase on the dev set.
17. **Cache-friendly context.** Keep a stable prefix (system prompt, spec, standards, `params.json` schema) and append-only context so cached input discounts apply. Avoid rewriting early messages.

### Tier 4: conditional, test before keeping

18. **Independent Auditor.** Same model, fresh context, standards plus one deliverable, never sees the Writer's success claims. Triggered by pain meter or unverified items only (audits cost tokens).
19. **Rendered views for the Auditor.** One composite image (front / top / right / iso with dimensions) for geometry tasks only. Backup to numeric checks, not a replacement. Needs a headless renderer in the container.
20. **Candidate tournament** (2-3 approaches in `attempt_a/`, `attempt_b/`). Only when the first attempt stalls. Select the **cheapest design that clears every hard check with adequate margin**, not the widest margin.
21. **Cost-shrink pass.** After everything passes, try a bounded number of cheaper variants (less material, smaller part), each re-verified. This is where cost-efficiency credit comes from. Stop at the budget.
22. **Standards clause index.** If search is unavailable, build a local index of the standards documents in the VM so the agent can look up clauses with a tool instead of re-reading files.
23. **Idle loop proper.** Work on something else while a slow solver runs; deliver results via a typed inbox at safe boundaries. Only worth it if dev tasks have slow tool calls.
24. **Vision for task inputs.** Only if the dev set shows failures reading drawings or plots.

### Cut (do not build)

K/V compression, zram tier, attention-level pinning, rolling window (need the runtime) · model-invented inline tags (need training) · character biography and unprompted conversation (training-only; sponsored models self-correct well) · web / licence search in the Auditor (likely stripped) · model-curated pinned context (large windows make it low value) · 24/7 behaviour (tasks are bounded).

---

## 5. Measurement protocol

1. Run the **official starter harness** on all 29 dev tasks first. Record score, cost, time per task. This is the baseline.
2. Add **one feature at a time**, re-run, keep a results table (score, cost, time, failures fixed, failures introduced).
3. Log every dev failure with a category: unit slip, param mismatch, missing constraint, broken file, wrong assumption, timeout, loop. This ranks what to build next.
4. **Proxy calibration:** compare the pain meter's verdict with the real dev verifier on each task. Track `meter says pass, verifier says fail`. This rate is the main honest number about the verification layer.
5. Run 3 times per config where budget allows; scores vary run to run.
6. Never keep a feature that does not improve score or cost on the dev set, even if it is clever.

---

## 6. Timeline (to 5 Jan 2027)

| Dates | Goal |
|---|---|
| 6-12 Dec | Read rules page, answer the unknowns below, get dev set and kit running, baseline on 2-3 models |
| 13-19 Dec | Tier 1 (params, linter, units, pain meter, regression guard); measure |
| 20-26 Dec | Tier 2 (checklist Tester, verifiers, calibration, dependency graph); measure |
| 27 Dec-1 Jan | Tier 3 (controller, ledger, plan paging, effort routing, cache); pick final model and config |
| 2-3 Jan | Freeze features; kit check; package; repo licence and README |
| 3-4 Jan | Writeup (2,000 words, 3 figures); submit with a day of buffer |

---

## 7. Writeup (Stage 1)

Three figures to plan from day one:
1. Architecture diagram (the flow above, simplified)
2. Ablation chart: score and cost per feature added
3. Failure taxonomy before vs after (or meter-vs-verifier agreement)

Story: a verification layer that is calibrated against the real verifier, plus an honest list of what made no difference. Keep all per-feature results, including nulls.

---

## 8. Open questions to settle first

- Full list of the 11 sponsored models, and is Opus 5.5 on it
- Can the harness call more than one model (e.g. cheap model for linting / boilerplate)
- Exact cost formula in Stage 2 and how it combines with score
- Is web search available at all; are package installs allowed in the container
- Which libraries are preinstalled (openpyxl, trimesh, ifcopenshell, a solver, a renderer)
- Which deliverable types the 29 dev tasks actually ask for
- How much free dev-time model access there is
- Typical tool-call duration (decides whether the idle loop matters)
- Context window of the chosen model in the proxy, and its compaction behaviour

---

## 9. Risks

- **Shared blind spots.** Writer and Tester are the same model. Mitigate: Tester writes checks from the spec, not the design; calibration on known cases; two-method checks.
- **Cost overrun.** Audits, tournaments and shrink passes multiply tokens. Everything token-expensive is triggered, not default.
- **Overbuilding.** Many features, small effect (the harness moves scores about 3 points). Ablations decide what ships.
- **Container limits.** 2 CPU and 4 GB rule out heavy FEA/CFD; verifiers must be light.
- **Time.** Four weeks. Tier 1 and 2 are the minimum viable entry.
