#!/usr/bin/env python3
"""Pre-submit guard: refuse a submission.yaml that is set up for local debugging.

usage: python scripts/presubmit.py [path/to/submission.yaml]      exit 0 = fine, 1 = problems (listed)

Why: the kit forwards no variable from --env-file to the serve container, so DEBUG_TRACE and DEBUG_FALLBACK_MODELS only
take effect when they are written under `env:` in submission.yaml. The same place is where they must not stay for a real
submission, together with a non-Google model (the competition accepts only google-cloud/<id>).
Stdlib only: a tiny reader for the flat shape this file has (top-level keys, one `env:` block).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ALLOWED_MODE = {"", "full"}


def read(text: str) -> tuple[dict[str, str], dict[str, str]]:
    top: dict[str, str] = {}
    env: dict[str, str] = {}
    in_env = False
    for raw in text.splitlines():
        line = re.sub(r"\s+#.*$", "", raw.rstrip())          # trailing comment
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] not in " \t":
            key, _, val = line.partition(":")
            in_env = key.strip() == "env" and not val.strip()
            if not in_env:
                top[key.strip()] = val.strip().strip("\"'")
        elif in_env:
            key, _, val = line.strip().partition(":")
            env[key.strip()] = val.strip().strip("\"'")
    return top, env


def check(text: str) -> list[str]:
    top, env = read(text)
    problems = []
    model = top.get("model_api", "")
    if not model.startswith("google-cloud/") or len(model) <= len("google-cloud/"):
        problems.append(f"model_api is {model!r}: a submission must use google-cloud/<id>")
    if top.get("model_base_url"):
        problems.append("model_base_url is set: that line is for local runs only, remove it")
    for key in sorted(env):
        if key.startswith("DEBUG_"):
            problems.append(f"env: {key} is set: debug variables must not ship")
    if env.get("PLE_MODE", "").lower() not in ALLOWED_MODE:
        problems.append(f"env: PLE_MODE={env['PLE_MODE']!r}: the ablation modes are for experiments, a submission runs 'full'")
    if not top.get("serve"):
        problems.append("serve: is missing")
    return problems


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1] / "submission.yaml"
    problems = check(path.read_text(encoding="utf-8"))
    for p in problems:
        print(f"PRESUBMIT FAIL: {p}")
    print("presubmit: ok" if not problems else f"presubmit: {len(problems)} problem(s) in {path}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
