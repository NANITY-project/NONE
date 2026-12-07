# NANITY PLE harness

An entry for the PLE competition (github.com/google-research/ple): a WebSocket harness that drives one model
through each task. Nothing in it names a task, discipline or file. Everything comes from the task text and the
project files at run time.

Per task: **Tester** explores the project files read-only and writes a checklist, verifier scripts and the
deliverable paths -> **Planner** -> controller loop: **Writer** step (tools act in the task container) -> deliverables
are copied back -> full check suite (manifest, linters, verifiers) -> independent **Auditor** on constraints no script
could decide. See PLE_HARNESS_PLAN.md.

| File | Role |
|---|---|
| `submission.yaml`, `serve.py`, `taskbridge.py` | the entry (taskbridge.py is the kit's, Apache-2.0) |
| `ple_harness/entry.py` | per-task pipeline |
| `ple_harness/remote.py` | tools in the task container, MCP search/describe/call, deliverables mirror |
| `ple_harness/{writer,tester,auditor,llm}.py` | model roles and the OpenAI-compatible client |
| `ple_harness/{controller,checks,painmeter,...}.py` | verification layer |
| `ple_harness/cli.py` | local-directory mode without the kit (`python -m ple_harness`), for quick experiments |

## Test it with the kit

```
git clone https://github.com/google-research/ple && cd ple       # the competition kit
uv tool install harbor==0.20.0 --with websockets
export HF_TOKEN=...                                             # after accepting the dataset terms on Hugging Face
# put this repo next to the kit as ../my-harness, committed (git add -A && git commit)

uv run python -m kit validate ../my-harness                     # submission.yaml only, no Docker
uv run python -m kit check ../my-harness [--no-smoke]           # build, model, smoke + MCP tasks
uv run python eval/run.py ../my-harness --tasks <one-dev-task>  # then all 29
```
Needs Docker; a dev task needs up to 6 CPUs and 16 GB RAM (eval/README.md). It will not fit on an 8 GB machine
next to a model: run the kit on the rented GPU box.

## Model

The competition accepts only `google-cloud/<id>` models, and `google-cloud/gemma-4-26b` is one of them, so
`submission.yaml` ships with it (via the kit's Vertex proxy: `kit/model_proxy`, see docs/models.md).

Gemma on your own server (local runs only, never submittable): serve it with tool calling enabled behind the kit's Caddy
gate (docs/local-models.md), then change two lines in `submission.yaml`:
```
model_api: openai-compatible/<served-model-name>
model_base_url: https://llm.example.org/v1        # placeholder; the real address is passed on the command line
```
```
echo MODEL_API_KEY=... >> local.env
uv run python -m kit check ../my-harness --env-file local.env --model-base-url http://localhost:8090/v1
```
The server must return tool calls, and `REASONING_EFFORT` (env in submission.yaml) is sent as `reasoning_effort`:
set it to `none` if your server rejects the field. Lower `MAX_OUTPUT_TOKENS` / `COMPACT_AT_TOKENS` for small contexts.

## Tests

`pip install -r requirements-dev.txt && pytest` (43 tests: verification layer, model client against fake servers,
remote layer, and `serve.py` over a real WebSocket against a fake evaluator).

## Known limits
- Not yet run in the kit's Docker or against a real model: `kit check` and `eval/run.py` are the next step.
- Non-streaming model calls (timeout 30 min, matching the egress proxy's idle limit), as in the kit's `minimal` sample.
- Deliverables must be files (not directories) of at most 10 MB; larger ones are skipped by the local checks only.
- One model per entry: the key only works for the declared model, so Tester, Planner, Writer and Auditor all use it.
- No dev-set numbers yet; every feature still needs an ablation before it is trusted.

Licence: MIT (taskbridge.py: Apache-2.0). The assumption status rules reimplement ideas from Project-Infinite (AGPLv3); no code was copied.
