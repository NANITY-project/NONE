#!/usr/bin/env python3
"""Docker-free stand-in for the PLE evaluator (kit/relay.py + Harbor), for Colab/Kaggle.

It does what the evaluator does, without containers:
  1. starts your harness (`serve` from submission.yaml) as a subprocess on $PORT
  2. connects over WebSocket, sends the `task` message
  3. runs the harness's exec / read_file / write_file / http requests LOCALLY
     (in the staged world directory, as the current user)
  4. ends on `done` / `error` / timeout (sends `cancel`), then optionally grades

    pip install websockets pyyaml
    python local_ple.py setup  <task_dir>
    python local_ple.py run    <task_dir> <harness_dir> [--timeout 3600] [--grade]
                               [--model-base-url URL --model-key KEY --model-name NAME] [--env-file F] [--env K=V]
    python local_ple.py grade  <task_dir>        # same as local_kit.py grade

<task_dir> = one PLE task folder (task.toml, instruction.md, environment/, tests/).
<harness_dir> = your entry (submission.yaml + serve.py), e.g. a sample_submissions/* copy.

NOT reproduced: network isolation, the egress proxy, read-only rootfs, uid 1000,
2 CPU / 4 GB limits, process killing at the end. Don't run untrusted harnesses.
"""
import argparse, asyncio, base64, json, os, shlex, subprocess, sys, time, urllib.request
from pathlib import Path

import websockets

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# local_kit is optional: the integrated NONE pipeline can run without it.
try:
    import local_kit  # optional legacy setup()/grade() helpers
except ImportError:
    local_kit = None

LIMITS = dict(exec_timeout_sec=600, max_output_bytes=100_000, max_write_bytes=10_000_000)


def trunc(b: bytes, n=LIMITS["max_output_bytes"]):
    if len(b) <= n:
        return b.decode("utf-8", "replace"), False
    h = n * 2 // 3
    return (b[:h] + b"\n...[truncated]...\n" + b[-(n - h):]).decode("utf-8", "replace"), True


def resolve(p, workdir):
    p = Path(p)
    return p if p.is_absolute() else Path(workdir) / p


async def handle(req, workdir, deadline, mcp):
    t = req.get("type")
    try:
        if t == "exec":
            left = max(1, int(deadline - time.time() - 2)) if deadline else 10**6
            to = min(req.get("timeout_sec") or 120, LIMITS["exec_timeout_sec"], left)
            p = await asyncio.create_subprocess_exec(
                "timeout", "-k", "5", str(to), "bash", "-c", req["command"], cwd=workdir,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True)
            out, _ = await p.communicate()
            text, cut = trunc(out)
            return dict(exit_code=p.returncode, output=text, truncated=cut,
                        timed_out=p.returncode in (124, 137))
        if t == "read_file":
            f = resolve(req["path"], workdir)
            if not f.is_file():
                return dict(ok=False, error=f"not a regular file: {f}")
            b = f.read_bytes()
            cut = len(b) > LIMITS["max_write_bytes"]
            return dict(ok=True, content_b64=base64.b64encode(b[:LIMITS["max_write_bytes"]]).decode(),
                        size=len(b), truncated=cut)
        if t == "write_file":
            f = resolve(req["path"], workdir)
            f.parent.mkdir(parents=True, exist_ok=True)
            b = base64.b64decode(req["content_b64"])
            with open(f, "ab" if req.get("append") else "wb") as fh:
                fh.write(b)
            return dict(ok=True, size=len(b))
        if t == "http":
            if not any(req["url"].startswith(u) for u in mcp):
                return dict(ok=False, error="url does not match any mcp_server")
            r = urllib.request.Request(req["url"], method=req.get("method") or "GET",
                                       headers=req.get("headers") or {},
                                       data=base64.b64decode(req["body_b64"]) if req.get("body_b64") else None)
            def go():
                try:
                    with urllib.request.urlopen(r, timeout=min(req.get("timeout_sec") or 120, 600)) as x:
                        return x.status, dict(x.headers), x.read()
                except urllib.error.HTTPError as e:
                    return e.code, dict(e.headers), e.read()
            s, h, body = await asyncio.to_thread(go)
            return dict(ok=True, status=s, headers=h, body_b64=base64.b64encode(body[:10**7]).decode(),
                        truncated=len(body) > 10**7)
    except Exception as e:  # report and keep the task going, like the real evaluator
        return dict(ok=False, error=f"{type(e).__name__}: {e}")
    return dict(ok=False, error=f"unknown type {t}")


async def session(url, instruction, workdir, timeout, mcp, log):
    deadline = time.time() + timeout if timeout else None
    final, usage = "", []
    async with websockets.connect(url, max_size=16 << 20, ping_interval=None) as ws:
        await ws.send(json.dumps(dict(
            type="task", protocol=1, session=os.urandom(8).hex(), instruction=instruction,
            workdir=str(workdir), limits=dict(agent_timeout_sec=int(timeout) if timeout else None, **LIMITS),
            mcp_servers=[dict(name=f"mcp{i}", url=u, transport="streamable-http") for i, u in enumerate(mcp)])))
        pending, cancelled = set(), False
        while True:
            left = (deadline - time.time()) if deadline else None
            if left is not None and left <= 0 and not cancelled:
                await ws.send(json.dumps(dict(type="cancel", reason="timeout")))
                cancelled, deadline = True, time.time() + 10
            if cancelled and left is not None and left <= 0:
                print("[ple] harness ignored cancel; ending"); break
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=min(left, 5) if left is not None else 5)
            except asyncio.TimeoutError:
                continue
            except websockets.ConnectionClosed:
                print("[ple] harness closed the socket"); break
            m = json.loads(raw)
            t = m.get("type")
            if t == "done":
                final = m.get("final_message", ""); break
            if t == "error":
                final = "ERROR: " + str(m.get("message")); break
            if t == "log":
                log.write(m.get("text", "") + "\n"); log.flush(); continue
            if t == "usage":
                usage.append(m); continue
            async def run(m=m):
                res = await handle(m, workdir, None if cancelled else deadline, mcp)
                if cancelled:
                    res = dict(ok=False, error="cancelled: the time is up")
                await ws.send(json.dumps(dict(type="result", id=m.get("id"), **res)))
            task = asyncio.create_task(run()); pending.add(task); task.add_done_callback(pending.discard)
    return final, usage


def load_env_file(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1); out[k.strip()] = v.strip().strip("\"'")
    return out


def cmd_run(a):
    import yaml
    task = Path(a.task_dir).resolve(); harness = Path(a.harness_dir).resolve()
    spec = yaml.safe_load((harness / "submission.yaml").read_text())
    if local_kit is None:
        raise SystemExit("legacy run mode requires local_kit.py; use `local_ple.py auto` for the integrated NONE pipeline")
    work = Path(a.world) / local_kit.TASK
    instr = Path(a.instruction or task / "instruction.md").read_text()
    port = a.port
    # precedence (low -> high): submission.yaml env < shell env < --env-file < --env KEY=VAL < --model-* flags
    env = {**{k: str(v) for k, v in (spec.get("env") or {}).items()}, **os.environ}
    if a.env_file: env.update(load_env_file(a.env_file))
    env.update(kv.split("=", 1) for kv in (a.env or []))
    env.update(PORT=str(port), MODEL_API=spec["model_api"])
    env.setdefault("MODEL_NAME", spec["model_api"].split("/", 1)[-1])
    if a.model_name: env["MODEL_NAME"] = a.model_name
    if a.model_base_url: env["MODEL_BASE_URL"] = a.model_base_url
    if a.model_key: env["MODEL_API_KEY"] = a.model_key
    env.setdefault("OPENAI_BASE_URL", env.get("MODEL_BASE_URL", ""))
    env.setdefault("OPENAI_API_KEY", env.get("MODEL_API_KEY", ""))
    missing = [k for k in ("MODEL_BASE_URL", "MODEL_API_KEY") if not env.get(k)]
    if missing: sys.exit(f"missing {missing}: pass --model-base-url/--model-key, --env-file, or export them")

    # The real build puts everything under /opt/harness (uv venv). Here: current interpreter, harness dir as {src}.
    serve = (a.serve or spec["serve"]).replace("/opt/harness/venv/bin/python", sys.executable)
    serve = serve.replace("{src}", str(harness)).replace("{port}", str(port))
    req = harness / "requirements.txt"
    install = a.install or (f"{sys.executable} -m pip install -q -r {req}" if req.is_file() else None)
    if install and not a.no_install:
        subprocess.check_call(install.replace("{src}", str(harness)), shell=True, cwd=harness)
    work.mkdir(parents=True, exist_ok=True)
    log = open(a.log, "w")
    proc = subprocess.Popen(serve, shell=True, cwd=harness, env=env, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        url = f"ws://127.0.0.1:{port}"
        for _ in range(120):  # server must accept within 120 s
            try:
                with __import__("socket").create_connection(("127.0.0.1", port), 1): break
            except OSError:
                if proc.poll() is not None: sys.exit(f"serve exited early, see {a.log}")
                time.sleep(1)
        final, usage = asyncio.run(session(url, instr, work, a.timeout, a.mcp or [], log))
    finally:
        try: os.killpg(proc.pid, 15)
        except ProcessLookupError: pass
    (work / "final_message.md").write_text(final)
    print("final message:\n", final[:3000])
    print("tokens:", sum(u.get("input_tokens", 0) for u in usage), "in /",
          sum(u.get("output_tokens", 0) for u in usage), "out")
    if a.grade:
        local_kit.grade(argparse.Namespace(task_dir=a.task_dir, world=a.world, bench="/tmp/benchmark", verbose=False))


def cmd_auto(a):
    """Run NONE's Tester -> Planner -> Writer -> Verifier -> Auditor pipeline locally."""
    from ple_harness.cli import run_task
    from ple_harness.config import Config, config_from_env
    from ple_harness.llm import LLMError

    if a.env_file:
        os.environ.update(load_env_file(a.env_file))
    for item in (a.env or []):
        if "=" not in item:
            raise SystemExit(f"invalid --env value {item!r}; expected KEY=VALUE")
        k, v = item.split("=", 1)
        os.environ[k] = v
    if a.model_name:
        os.environ["MODEL_NAME"] = a.model_name
    if a.model_base_url:
        os.environ["MODEL_BASE_URL"] = a.model_base_url
    if a.model_key:
        os.environ["MODEL_API_KEY"] = a.model_key
    if a.timeout:
        os.environ["MAX_SECONDS"] = str(a.timeout)

    cfg = Config.load(a.config) if a.config else config_from_env()
    if a.timeout:
        cfg.max_seconds = a.timeout
    if a.required_file:
        cfg.required_files = list(a.required_file)
    if a.deliverable:
        cfg.deliverables = list(a.deliverable)
    if a.max_cost is not None:
        cfg.max_cost_usd = a.max_cost
    if a.max_tokens is not None:
        cfg.max_tokens = a.max_tokens

    if not cfg.model or cfg.model == "unset":
        raise SystemExit("missing model: set --model-name or MODEL_NAME")
    if not cfg.required_files:
        print("[ple] warning: no --required-file/config required_files; manifest validation is limited")
    task_dir = Path(a.task_dir).resolve()
    if not task_dir.is_dir():
        raise SystemExit(f"task directory does not exist: {task_dir}")
    workdir = Path(a.workdir).resolve()
    try:
        report = run_task(cfg, task_dir, workdir, phase=a.phase,
                          plan=not a.no_plan, audit=not a.no_audit)
    except LLMError as e:
        raise SystemExit(f"model access failed: {e}") from e
    print(json.dumps(report, indent=2))
    return 0 if report.get("stop_reason") == "clean" else 2


def main(argv=None):
    ap = argparse.ArgumentParser(description="Local PLE runner with integrated NONE automation")
    sp = ap.add_subparsers(dest="cmd", required=True)

    # Legacy evaluator-protocol mode is preserved.
    for n in ("setup", "grade", "run"):
        q = sp.add_parser(n)
        q.add_argument("task_dir")
        q.add_argument("--world", default="/app/files")
        if n == "run":
            q.add_argument("harness_dir")
            q.add_argument("--timeout", type=float, default=3600)
            q.add_argument("--port", type=int, default=8765)
            q.add_argument("--grade", action="store_true")
            q.add_argument("--instruction")
            q.add_argument("--serve")
            q.add_argument("--install")
            q.add_argument("--no-install", action="store_true")
            q.add_argument("--mcp", action="append")
            q.add_argument("--log", default="serve.log")
            q.add_argument("--env-file")
            q.add_argument("--env", action="append", metavar="KEY=VAL")
            q.add_argument("--model-name")
            q.add_argument("--model-base-url")
            q.add_argument("--model-key")

    # New direct mode: uses NONE locally; no WebSocket evaluator or local_kit required.
    q = sp.add_parser("auto", help="run the integrated NONE autonomous pipeline on a local task")
    q.add_argument("task_dir")
    q.add_argument("--workdir", default="./ple-work")
    q.add_argument("--config", help="NONE config.json; otherwise use environment settings")
    q.add_argument("--timeout", type=float, default=21600)
    q.add_argument("--phase", default="design")
    q.add_argument("--no-plan", action="store_true")
    q.add_argument("--no-audit", action="store_true")
    q.add_argument("--required-file", action="append")
    q.add_argument("--deliverable", action="append")
    q.add_argument("--model-name")
    q.add_argument("--model-base-url")
    q.add_argument("--model-key")
    q.add_argument("--env-file")
    q.add_argument("--env", action="append", metavar="KEY=VAL")
    q.add_argument("--max-cost", type=float)
    q.add_argument("--max-tokens", type=int)

    a = ap.parse_args(argv)
    if a.cmd == "auto":
        return cmd_auto(a)
    if a.cmd == "run":
        cmd_run(a)
        return 0
    if local_kit is None:
        raise SystemExit(f"{a.cmd} mode requires local_kit.py, which is not included in this bundle")
    a.bench = "/tmp/benchmark"
    a.verbose = False
    (local_kit.setup if a.cmd == "setup" else local_kit.grade)(a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
