#!/usr/bin/env python3
"""Unofficial Docker-free runner/grader for PLE `checks` tasks. For a throwaway Colab VM only.

It writes to /filesystem, /tests, /logs and /opt, like the task containers do.

    python colab_grade.py prepare wind-diaphragm-shear   # inputs + Python envs (no graders)
    python colab_grade.py grade   wind-diaphragm-shear   # with no submission: self-test, expect 0
    python colab_grade.py run     wind-diaphragm-shear --timeout 3600
    python colab_grade.py grade   wind-diaphragm-shear

Needs HF_TOKEN in the environment. Run from the NONE repo folder.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = "google/physical-engineerings-last-exam"
CACHE = Path("ple-grade").resolve()
AGENT_VENV = Path("/opt/ple-agent")
GRADER_VENV = Path("/opt/ple-grader")
TESTS = Path("/tests")
LOGS = Path("/logs/verifier")
MARKER = ".colab_grade"


def sh(*cmd, **kw):
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def fetch(task, *parts):
    from huggingface_hub import snapshot_download
    snapshot_download(repo_id=REPO, repo_type="dataset", local_dir=str(CACHE),
                      allow_patterns=[f"tasks/{task}/{p}" for p in parts])
    return CACHE / "tasks" / task


def artifact(task_dir):
    data = tomllib.loads((task_dir / "task.toml").read_text())
    if data.get("metadata", {}).get("grading") != "checks":
        sys.exit("only `checks` tasks are supported; this one needs an LLM judge")
    path = Path(data["artifacts"][0])
    if path.parts[1] != "filesystem":
        sys.exit(f"unsupported deliverable path: {path}")
    return path


def make_venv(venv, *requirement_files):
    if not shutil.which("uv"):
        sh(sys.executable, "-m", "pip", "install", "-q", "uv")
    if not (venv / "bin/python").exists():
        sh("uv", "venv", "-q", "--seed", "--python", "3.12", venv)
    for req in requirement_files:
        sh("uv", "pip", "install", "-q", "--python", venv / "bin/python", "-r", req)


def remove_graders(task):
    """The model has a root shell here, so graders must not be on disk while it works."""
    for root in (CACHE, Path("ple-tasks")):
        shutil.rmtree(root / "tasks" / task / "tests", ignore_errors=True)
    if (TESTS / MARKER).exists():
        shutil.rmtree(TESTS)


def prepare(a):
    src = fetch(a.task, "task.toml", "instruction.md", "environment/**")
    work = artifact(src).parent.parent
    remove_graders(a.task)
    if shutil.which("apt-get"):
        sh("apt-get", "install", "-y", "-qq", "poppler-utils", "jq", "file", "zip", "unzip", "libgomp1")
    if work.exists():
        if not a.fresh:
            sys.exit(f"{work} already exists. Add --fresh to delete it (and any submission in it).")
        shutil.rmtree(work)
    shutil.copytree(src / "environment" / "filesystem" / work.name, work)
    reqs = [Path("requirements.txt"), src / "environment" / "requirements.txt"]
    make_venv(AGENT_VENV, *[r for r in reqs if r.is_file()])
    print(f"ready: {work}")


def run(a):
    src = CACHE / "tasks" / a.task
    work = artifact(src).parent.parent
    remove_graders(a.task)
    # Give NONE the instruction only, not the whole dataset folder.
    clean = CACHE / "clean" / a.task
    shutil.rmtree(clean, ignore_errors=True)
    clean.mkdir(parents=True)
    for name in ("task.toml", "instruction.md"):
        shutil.copy(src / name, clean / name)
    script = next((p for p in (Path("local_ple.py"), Path("local_ple .py")) if p.is_file()), None)
    if script is None:
        sys.exit("local_ple.py not found: run this from the NONE repo folder")
    env = {**os.environ, "PATH": f"{AGENT_VENV}/bin:{os.environ['PATH']}",
           "HF_TOKEN": "", "HF_TOKENS": ""}  # empty values stop the env file restoring them
    code = subprocess.run(
        [str(AGENT_VENV / "bin/python"), str(script), "auto", str(clean), "--workdir", str(work),
         "--timeout", str(a.timeout), "--required-file", "output/submission.zip",
         "--deliverable", "output/submission.zip"], env=env).returncode
    print(f"NONE exited with code {code}; now run: grade {a.task}")


def grade(a):
    if TESTS.exists() and not (TESTS / MARKER).exists():
        sys.exit("/tests already exists and was not made by this script; not touching it")
    src = fetch(a.task, "task.toml", "tests/**")
    art = artifact(src)
    shutil.rmtree(TESTS, ignore_errors=True)
    shutil.copytree(src / "tests", TESTS)
    (TESTS / MARKER).touch()
    make_venv(GRADER_VENV, TESTS / "requirements.txt")
    LOGS.mkdir(parents=True, exist_ok=True)
    for old in LOGS.iterdir():
        shutil.rmtree(old) if old.is_dir() else old.unlink()
    art.parent.mkdir(parents=True, exist_ok=True)
    env = {"PATH": f"{GRADER_VENV}/bin:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/root"),
           "PYTHONDONTWRITEBYTECODE": "1", "OPENBLAS_NUM_THREADS": "1",
           "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    print(f"submission: {art} ({'found' if art.is_file() else 'MISSING, so this is a self-test'})")
    try:
        with open(LOGS / "test-stdout.txt", "w") as log:
            subprocess.run(["bash", str(TESTS / "test.sh")], cwd="/filesystem", env=env,
                           stdout=log, stderr=subprocess.STDOUT, timeout=4800)
    finally:
        remove_graders(a.task)
    reward, failed = LOGS / "reward.txt", LOGS / "GRADER_FAILED.txt"
    if failed.exists() or not reward.exists():
        print("GRADER DID NOT RUN, so there is no score.")
        print(failed.read_text() if failed.exists() else "")
        print((LOGS / "test-stdout.txt").read_text()[-3000:])
        sys.exit(1)
    print(f"UNOFFICIAL score for {a.task}: {reward.read_text().strip()}  (details in {LOGS})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "run", "grade"])
    ap.add_argument("task")
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--fresh", action="store_true")
    args = ap.parse_args()
    {"prepare": prepare, "run": run, "grade": grade}[args.cmd](args)
