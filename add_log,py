from pathlib import Path

LOGGER = '''
# --- transcript logging ---
def _plog(**row):
    import json, os, time
    with open(os.environ.get("PLE_TRANSCRIPT", "/content/transcript.jsonl"), "a") as f:
        f.write(json.dumps({"t": time.time(), **row}, default=str) + "\\n")
    kind = row["kind"]
    if kind == "tool":
        text = f"{row['name']} {json.dumps(row['args'], default=str)[:300]}\\n    -> {row['result'][:300]}"
    else:
        text = (row.get("text") or str(row.get("calls", "")))[:500]
    print(f"[{time.strftime('%H:%M:%S')}] {kind}: {text}", flush=True)
'''
PATCHES = {
    "ple_harness/llm.py": '''
_chat = LLMClient.chat
def _logged_chat(self, *a, **k):
    try:
        r = _chat(self, *a, **k)
    except Exception as e:
        _plog(kind="error", text=str(e)[:1000])
        raise
    _plog(kind="reply", text=r.text, calls=[c.name for c in r.tool_calls], stop=r.stop,
          tokens_in=r.tokens_in, tokens_out=r.tokens_out)
    return r
LLMClient.chat = _logged_chat
''',
    "ple_harness/tools.py": '''
_run = Toolbox.run
def _logged_run(self, name, args):
    out = _run(self, name, args)
    _plog(kind="tool", name=name, args=args, result=str(out)[:1500])
    return out
Toolbox.run = _logged_run
''',
}
for path, patch in PATCHES.items():
    p = Path(path)
    original = p.read_text().split("\n# --- transcript logging ---")[0]   # drop an older logger
    p.write_text(original + LOGGER + patch)
    print("added logging to", path)
