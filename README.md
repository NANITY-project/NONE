# NANITY PLE harness (NONE)
**DISCONTINUED TO FOCUS ON NECTAR 8 MODEL**

An entry for the PLE competition (github.com/google-research/ple): a WebSocket harness that drives one model through
each task. Nothing in it names a task, a discipline or a file. Everything comes from the task text and the project
files at run time.

## Architecture

One model, no writer/auditor/tester roles, checking done in deterministic code. Per task:

```
plan -> ENGINE division -> RAW division -> compare -> repair (up to 2 rounds) -> final message
```

1. **Plan** (read-only): a brief, ordered steps, deliverable paths, and a register of the task's own requirements
   (original wording kept, each item assigned to a step).
2. **ENGINE division** runs first: the model plus the engines (calculators and worked examples) produces an input table,
   results, a checklist and verifier scripts.
3. **RAW division**, blind to the engine: the model alone plus two failure databases (`failures.py`: general and CAD),
   retrieving only entries that match the step. It writes the deliverables and its own input table.
4. **Compare** (`compare.py`, code): inputs first, then results, with unit conversion and tolerances
   (`PLE_RTOL_INPUTS` 0.001, `PLE_RTOL_RESULTS` 0.02). Both sides are graded (`grade.py`: critic checks plus verifier
   results). There is no answer key and no winner.
5. **Repair**: RAW sees the engine answer and the grading, repairs, and gives one verdict per numbered difference. Ids
   without a verdict get one follow-up, and any still unjudged are listed in the final message. A second round runs only
   while the first made progress (`PLE_REPAIR_ROUNDS`, default 2). If a repair makes blocking findings worse, the earlier
   files are restored.

Time split: plan 10% of the time left, ENGINE 30%, RAW 65% of what remains, compare and repair the rest.

Other behaviour:

- Every division and step starts with a fresh context holding only the task, brief, current step and saved values.
- Each input row carries a verbatim quote that code checks against the cited file. On a difference, RAW is shown the text
  around both citations. Every mismatch is appended to `state/input_mismatches.jsonl`.
- At the start the harness probes which Python modules exist in the task container, so the model stops importing
  libraries that are missing.
- Calculators flag inputs outside a plausible range and list each parameter's expected unit.
- Results with no calculator or verifier behind them are flagged inside the grade and listed as unverified in the final
  message.
- Tool errors name the expected arguments with an example, and a misspelled path lists the real files.

## Settings

Set these under `env:` in `submission.yaml`. The kit forwards no other variable from `--env-file` to the harness.

| Variable | Default | Meaning |
|---|---|---|
| `PLE_MODE` | `full` | `alone` (model only), `plan` (model with planning), `full`. For ablations on one fixed model. |
| `PLE_ENGINES` | on | `0` removes the engine tools and prompt text. |
| `PLE_REPAIR_ROUNDS` | `2` | Maximum repair rounds. |
| `PLE_PLAN_ATTEMPTS` | `2` | Planner retries. |
| `PLE_RTOL_INPUTS` / `PLE_RTOL_RESULTS` | `0.001` / `0.02` | Compare tolerances. |
| `REASONING_EFFORT` | `high` | Sent as `reasoning_effort`; use `none` if a server rejects it. |
| `MAX_OUTPUT_TOKENS`, `COMPACT_AT_TOKENS` | `16000`, `90000` | Lower them for small contexts. |
| `DEBUG_TRACE` | off | Prints model turns live, and writes the comparison, per-difference verdicts and input mismatches to the evaluator log. **Debug only.** |
| `DEBUG_FALLBACK_MODELS` | off | Comma-separated model IDs to rotate to on 429/503/unavailable. **Debug only.** |

The harness's own state folder is a temp dir inside the container and disappears when it stops. With `DEBUG_TRACE=1` the
important parts are copied to `agent/serve.log` in the kit's output folder.

## Run it with the kit

One-time setup (Arch: use `sudo pacman -Syu --needed docker docker-buildx docker-compose uv git`, enable Docker, and reboot):

```fish
mkdir -p ~/ple-run
git clone https://github.com/google-research/ple.git ~/ple-run/ple
git clone https://github.com/NANITY-project/NONE.git ~/ple-run/NONE
ln -sfn ~/ple-run/NONE ~/ple-run/my-harness
uv tool install harbor==0.20.0 --with websockets
fish_add_path -U ~/.local/bin
printf 'GEMINI_API_KEY=...\nHF_TOKEN=...\n' > ~/ple-run/local.env && chmod 600 ~/ple-run/local.env
```

Accept the dataset terms on Hugging Face first. Keep `local.env` outside the repo. Model IDs are the API IDs (for example
`gemini-4-hydrogen`), not display names. `model_api` needs the provider prefix: `gemini/<id>` for a local free-tier run.

A debug run on one task, with live output and model failover:

```fish
cd ~/ple-run/NONE
git pull --rebase
sed -i 's|^model_api:.*|model_api: gemini/MODEL_ID|' submission.yaml
sed -i '/^env:/a\  DEBUG_TRACE: "1"\n  DEBUG_FALLBACK_MODELS: "ID_TWO,ID_THREE"' submission.yaml
git -c user.name=dev -c user.email=dev@example.com commit -am "local debug settings"

set -x HARBOR ~/.local/bin/harbor
cd ~/ple-run/ple
uv run python eval/run.py ../my-harness --tasks wind-diaphragm-shear --env-file ../local.env --no-export --out ../runs/run1
```

The kit runs the committed version, so commit before every run. Use a new `--out` folder each time. A run needs Docker and
(per the kit) up to 6 CPUs and 16 GB RAM, so use a rented machine if your PC is small.

Watch it from a second terminal:

```fish
docker logs -f (docker ps --filter name=plebench-serve --format '{{.Names}}' | head -1)
tail -f ~/ple-run/runs/run1/attempt1/harbor.log
```

The container name changes every run. The kit's `validate` (only checks `submission.yaml`) and `check` (builds, calls the
model, runs smoke tasks) are optional, and `check` spends model requests:

```fish
uv run python -m kit validate ../my-harness
uv run python -m kit check ../my-harness --env-file ../local.env --no-smoke
```

## Reading a result

The score and a path to `results.json` print at the end. The detail is under
`runs/<out>/attempt1/jobs/dev/<task>__<id>/`:

- `verifier/metrics.json`: `parse_ok`, register rows (`matched`, `wrong_rows`, `precision`, `registered_families`,
  `touched_families`), cost against the certified bound, and per scenario the `failed` and `unregistered` family lists.
  A family earns credit only when it is satisfied **and** registered, so a long `unregistered` list is lost score.
- `agent/serve.log`: the live trace, the final message, the comparison and the verdicts (with `DEBUG_TRACE=1`).
- `agent/egress.log`: what the model proxy saw.

The final message (cross-check counts, repair verdicts, open critic findings, unverified numbers) is hidden by the kit for
some tasks, so read it in `serve.log`.

## Before a real submission

```fish
python scripts/presubmit.py        # fails on DEBUG_* variables, model_base_url, PLE_MODE other than full,
                                   # or a model_api that is not google-cloud/<id>
```

Set `model_api` back to `google-cloud/<id>`, remove the `DEBUG_*` lines, check that git authorship contains no personal
address you do not want public, and commit.

## Files

| File | Role |
|---|---|
| `submission.yaml`, `serve.py`, `taskbridge.py` | the entry (`taskbridge.py` is the kit's, Apache-2.0) |
| `ple_harness/entry.py` | per-task pipeline |
| `ple_harness/{plan,division,tables,compare,grade,critic,failures}.py` | the pipeline stages |
| `ple_harness/failover.py` | debug-only model rotation |
| `ple_harness/remote.py` | tools in the task container, MCP search/describe/call, deliverables mirror |
| `ple_harness/llm.py` | OpenAI-compatible client (keeps Gemini thought signatures) |
| `ple_harness/{writer,tester,auditor,controller,checks,painmeter,...}.py` | roles and verification layer |
| `ple_harness/engines/` | the calculators and the CAD tools |
| `ple_harness/cli.py` | local-directory mode without the kit (`python -m ple_harness`) |
| `scripts/presubmit.py` | pre-submit guard |
| `ple_harness/engines/library/` | the offline formula library, one module per field |
| `CALCULATORS.md`, `scripts/catalog.py` | generated list of every calculator |
| `PLE_HARNESS_PLAN.md` | design notes |

## Engines (`ple_harness/engines/`)

Two deterministic engines the model calls instead of doing arithmetic itself. Standard library only (`pint` is used for
unit conversion when present, with a built-in fallback table).

- **Engine 1, engineering**: calculators across `general`, `structural`, `civil`, `electrical`, `mechanical`, `robotics` and `controls`
  (machine design, trusses, continuous beams and critical path included). Each
  has a formula, inputs with units, a source, a "use when" and caveats, and returns the value, a step trace and warnings.
  Its **method cards** say which calculators to use, and in what order, for a situation.
- **Engine 2, CAD**: signed dimension deviation, box and pipe/duct clearance, clash matrix, tolerance stacks, polygon
  tests, hole and edge spacing, readers for ASCII DXF and STL, and revision checks (DXF diff, schedule diff, tag cross-check).
- **Rule: formulas only.** No code tables (ampacities, wind or seismic factors, soil values, standard sizes) and no
  edition of any standard are stored. They are inputs taken from the task's own documents.
- **Model-facing:** `engine_search(query)` and `engine_call(name, args_json)`. **Verifier-facing:** verifier scripts can
  `from ple_harness.engines import value, output, require` to recompute a number independently.
- **Adding a calculator:** write a function with the `@calc(...)` decorator in the right discipline file, add a test with a
  worked or textbook value, and list it in a card's `uses` if it belongs to a procedure. A test fails if a card names a
  calculator that does not exist.
  New single formulas go in `engines/library/` with `formula(...)`, which registers the example too; then run
  `python scripts/catalog.py`.

## Tests

```
pip install -r requirements-dev.txt pint && pytest
```

About 200 tests: verification layer, model client against fake servers, remote layer, `serve.py` over a real WebSocket
against a fake evaluator, the engines, and regression tests for each bug found in the first dev run (`tests/test_bugfixes.py`).
`test_core.py::test_units_and_magnitudes` needs `pint`, which `requirements-dev.txt` does not list yet.

## Status and limits

- First real-kit dev run (wind-diaphragm-shear, `gemini-3.1-flash-lite`, before the bug-fix patch): score 0.022. The package
  parsed and the register had no wrong rows, but most families failed or were not registered. The fixes since then have not
  yet been re-run in the kit.
- Not yet addressed: reading IFC and point-cloud files properly (a model guessed the building size from raw coordinates),
  turning verified quotes into the competition's constraint register, and calculators for the diaphragm and wind methods
  some tasks require.
- Non-streaming model calls (timeout 30 minutes, matching the egress proxy's idle limit).
- Deliverables must be files of at most 10 MB.
- One model per entry: the key only works for the declared model.
- Every feature still needs an ablation (`PLE_MODE`, `PLE_ENGINES`) before it is trusted.

Licence: MIT (`taskbridge.py`: Apache-2.0). The assumption status rules reimplement ideas from Project-Infinite (AGPLv3); no
code was copied.

## Pre-submit sanity check

`python check_submission.py <submission.zip | folder | file.xlsx>` fails (exit 1) on any worksheet with fewer than 2 populated
rows, any empty file and any empty zip member. It has its own reader and never touches grader code. The same sheet rule runs
inside the harness as a minor (non-blocking) Critic warning, because some tasks legitimately want a one-row sheet.
