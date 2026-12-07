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

Fully automated local stack (NEW in this version):

    python local_ple.py bootstrap [--hf-token TOKEN] [--model gemma3:12b-it-q4_K_M] [--max-workers N]
        installs python deps, installs+starts Ollama (no root needed), pulls the model,
        derives a tools-capable variant (Ollama's stock gemma3 templates reject tools;
        the variant reuses the same weights via RENDERER/PARSER functiongemma, Ollama >= 0.12),
        downloads the PLE dev tasks from google/physical-engineerings-last-exam with
        hf_transfer acceleration, writes local_ple.env, then smoke-tests tool calling.
    python local_ple.py status      # what is installed / running / downloaded
    python local_ple.py tasks       [--download] [--list] [--tasks id,id]
    python local_ple.py smoke        # tool-call check through Ollama's OpenAI endpoint
    python local_ple.py auto <task-dir-or-id>    # NONE pipeline; auto-loads local_ple.env
    python local_ple.py runall                 # every downloaded task, one by one

NOTEBOOK / COLAB-SAFE DOWNLOADS (v3): the tasks/ tree holds ~33k small files, and
progress bars / percentage spam flood the notebook frontend until the tab crashes.
So this version:
  * disables every Hugging Face progress bar (HF_HUB_DISABLE_PROGRESS_BARS=1, set at
    import time + the runtime kill-switch) - nothing renders per file anymore;
  * downloads with max_workers=16 parallel connections (--max-workers to change);
  * retries transient failures - already-downloaded files are skipped, so an
    interrupted run resumes where it stopped;
  * prints ONE plain status line per minute ("tasks download: 12000/33210 files");
  * sends `ollama pull` output to ~/.ollama/pull.log and prints one 30 s status line.
Set PLE_PROGRESS=1 to bring the old verbose behavior back.

<task_dir> = one PLE task folder (task.toml, instruction.md, environment/, tests/).
<harness_dir> = your entry (submission.yaml + serve.py), e.g. a sample_submissions/* copy.

NOT reproduced: network isolation, the egress proxy, read-only rootfs, uid 1000,
2 CPU / 4 GB limits, process killing at the end. Don't run untrusted harnesses.
"""
import argparse, asyncio, base64, concurrent.futures, fnmatch, importlib.util, json, os, platform, re, shutil, subprocess, sys, tarfile, tempfile, time, urllib.request, urllib.error
from pathlib import Path

# ---------------------------------------------------------------------------
# notebook / Colab protection: kill EVERY progress bar before anything imports
# huggingface_hub. The tasks/ tree holds ~33k small files, and tqdm output floods
# the notebook frontend until the tab crashes. PLE_PROGRESS=1 brings bars back.
# ---------------------------------------------------------------------------
if os.environ.get("PLE_PROGRESS") != "1":
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"      # huggingface_hub bars
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ.setdefault("TQDM_DISABLE", "1")           # stdlib tqdm anywhere downstream
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")   # survive slow notebook egress

try:
    import websockets
except ImportError:          # the automation commands must run on a bare machine
    websockets = None

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# local_kit is optional: the integrated NONE pipeline can run without it.
try:
    import local_kit  # optional legacy setup()/grade() helpers
except ImportError:
    local_kit = None

try:
    import tomllib  # py >= 3.11
except ImportError:
    tomllib = None

LIMITS = dict(exec_timeout_sec=600, max_output_bytes=100_000, max_write_bytes=10_000_000)

# ---------------------------------------------------------------------------
# automation defaults
# ---------------------------------------------------------------------------
DEFAULT_MODEL = "gemma3:12b-it-q4_K_M"
DEFAULT_OLLAMA_HOST = "127.0.0.1:11434"
DEFAULT_TASKS_REPO = "google/physical-engineerings-last-exam"
DEFAULT_TASKS_DIR = "ple-tasks"
DEFAULT_ENV_FILE = "local_ple.env"
HF_TOKEN_VARS = ("HF_TOKEN", "HF_TOKENS")
RAM_WARN_SLACK_GB = 4.0          # KV cache + interpreter headroom on top of the weights


def log(msg):
    print(f"[ple] {msg}")


def ram_slack_gb(size_gb):
    return RAM_WARN_SLACK_GB if size_gb >= 4 else 2.0


def total_ram_gb():
    try:
        if platform.system() == "Linux":
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1e6      # kB -> GB
        elif platform.system() == "Darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout.strip()
            if out.isdigit():
                return int(out) / 1e9
    except Exception:
        pass
    return None


def model_size_gb(model):
    m = model.lower()
    if "27b" in m: return 17.0
    if "12b" in m: return 8.1
    if "4b" in m: return 3.4
    if "1b" in m: return 1.2
    if "270m" in m: return 0.3
    return 8.0


def http_json(url, payload=None, timeout=30, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})},
                                 method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def ollama_tags(host):
    try:
        return http_json(f"http://{host}/api/tags", timeout=5)
    except Exception:
        return None


def ollama_version(host):
    try:
        return http_json(f"http://{host}/api/version", timeout=5).get("version", "?")
    except Exception:
        return None


def find_ollama_bin(explicit=None):
    for cand in [explicit, os.environ.get("OLLAMA_BIN"), shutil.which("ollama"),
                 Path.home() / ".local/bin/ollama", "/usr/local/bin/ollama", "/usr/bin/ollama",
                 "/opt/ollama/bin/ollama", Path.home() / ".ollama/bin/ollama"]:
        if cand and Path(cand).is_file() and os.access(str(cand), os.X_OK):
            return Path(cand)
    return None


def download_file(url, dest, label=""):
    """Stream a file to disk. Notebook-safe: one plain status line per minute
    (the old \r-per-5% percentage line is what flooded Colab cells)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "local_ple"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as fh:
        total = int(r.headers.get("Content-Length") or 0)
        got, last = 0, time.time()
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            fh.write(chunk)
            got += len(chunk)
            if time.time() - last >= 60:
                what = f"{got / 1e9:.2f}/{total / 1e9:.2f} GB" if total else f"{got / 1e9:.2f} GB"
                log(f"{label}: {what}")
                last = time.time()
    return dest


def _extract_tar(path, dest):
    with tarfile.open(path) as tf:
        try:
            tf.extractall(dest, filter="data")
        except TypeError:                       # older python without the filter kwarg
            tf.extractall(dest)


def _extract_zst(src, dest):
    """Unpack a .tar.zst without the zstd binary (python 'zstandard' pip package), streamed."""
    try:
        import zstandard
    except ImportError:
        log("installing the 'zstandard' package to unpack the Ollama tarball")
        if not pip_install(["zstandard"]):
            raise SystemExit("[ple] pip install zstandard failed; install the zstd system package and re-run")
        import zstandard
    with open(src, "rb") as fin:
        with zstandard.ZstdDecompressor().stream_reader(fin) as reader:
            with tarfile.open(fileobj=reader, mode="r|") as tf:
                try:
                    tf.extractall(dest, filter="data")
                except TypeError:               # older python without the filter kwarg
                    tf.extractall(dest)


def _locate_user_ollama(dest):
    for cand in (dest / "bin/ollama", dest / "ollama"):
        if cand.is_file():
            if cand != dest / "bin/ollama":
                (dest / "bin").mkdir(exist_ok=True)
                shutil.copy2(cand, dest / "bin/ollama")
            return dest / "bin/ollama"
    raise SystemExit("[ple] could not find the ollama binary after extraction")


def install_ollama_user_tgz(arch_name):
    """No-root install: extract the official tarball under ~/.local (bin + lib/ollama)."""
    dest = Path.home() / ".local"
    dest.mkdir(exist_ok=True)
    base = f"https://ollama.com/download/ollama-linux-{arch_name}"
    tgz = Path(tempfile.gettempdir()) / f"ollama-{arch_name}.tgz"
    zst = Path(tempfile.gettempdir()) / f"ollama-{arch_name}.tar.zst"
    try:
        try:  # 1) .tgz asset when the release ships one (pure stdlib)
            download_file(f"{base}.tgz", tgz, "downloading Ollama")
            _extract_tar(tgz, dest)
            return _locate_user_ollama(dest)
        except urllib.error.HTTPError:
            pass  # 2) .tar.zst-only release
        download_file(f"{base}.tar.zst", zst, "downloading Ollama")
        if shutil.which("zstd"):
            subprocess.check_call(f'zstd -d -c "{zst}" | tar -x -C "{dest}"', shell=True)
        else:
            _extract_zst(zst, dest)
        return _locate_user_ollama(dest)
    finally:
        tgz.unlink(missing_ok=True)
        zst.unlink(missing_ok=True)


def install_ollama():
    """Install Ollama: official script when root/sudo is available, user tarball otherwise."""
    system, machine = platform.system(), platform.machine()
    if system == "Linux":
        arch = {"x86_64": "amd64", "aarch64": "arm64", "armv7l": "arm", "armv6l": "arm"}.get(machine)
        if arch is None:
            raise SystemExit(f"[ple] unsupported linux arch {machine}; install Ollama manually from ollama.com")
        have_root = os.geteuid() == 0 if hasattr(os, "geteuid") else False
        if not have_root and shutil.which("sudo") and subprocess.run(
                ["sudo", "-n", "true"], capture_output=True).returncode == 0:
            have_root = True
        if have_root:
            log("installing Ollama with the official script (root); installer output goes to a log")
            ilog = Path(tempfile.gettempdir()) / "ollama-install.log"
            with open(ilog, "w") as fh:
                rc = subprocess.run("curl -fsSL https://ollama.com/install.sh | sh",
                                    shell=True, stdout=fh, stderr=subprocess.STDOUT).returncode
            if rc != 0:
                raise SystemExit(f"[ple] Ollama install failed (log: {ilog}):\n"
                                 f"{ilog.read_text(errors='replace')[-1500:]}")
            binp = find_ollama_bin()
            if binp:
                return binp
            raise SystemExit("[ple] install.sh finished but no ollama binary was found")
        log(f"no root: user-level install of Ollama to ~/.local (linux-{arch})")
        return install_ollama_user_tgz(arch)
    if system == "Darwin":
        if shutil.which("brew"):
            log("installing Ollama with Homebrew")
            subprocess.check_call(["brew", "install", "ollama"])
            binp = find_ollama_bin()
            if binp:
                return binp
        log("no brew/root: user-level install of the official darwin tarball to ~/.local")
        dest = Path.home() / ".local"
        dest.mkdir(exist_ok=True)
        tmp = Path(tempfile.gettempdir()) / "ollama-darwin.tgz"
        download_file("https://ollama.com/download/ollama-darwin.tgz", tmp, "downloading Ollama")
        _extract_tar(tmp, dest)
        tmp.unlink(missing_ok=True)
        for cand in (dest / "bin/ollama", dest / "ollama"):
            if cand.is_file():
                return cand
        raise SystemExit("[ple] could not find the ollama binary after extraction")
    raise SystemExit(f"[ple] automated Ollama install is not supported on {system}; install it from ollama.com "
                     "and re-run bootstrap (an existing `ollama` on PATH is detected automatically)")


def start_ollama_server(binp, host, context_length):
    if ollama_tags(host):
        log(f"Ollama already serving at {host} ({ollama_version(host) or 'version ?'})")
        return True
    env = {**os.environ, "OLLAMA_HOST": host,
           "OLLAMA_NUM_PARALLEL": os.environ.get("OLLAMA_NUM_PARALLEL", "1"),
           "OLLAMA_KEEP_ALIVE": os.environ.get("OLLAMA_KEEP_ALIVE", "-1")}
    if context_length:
        env["OLLAMA_CONTEXT_LENGTH"] = str(context_length)
    logdir = Path.home() / ".ollama"
    logdir.mkdir(exist_ok=True)
    logf = open(logdir / "serve.log", "a")
    subprocess.Popen([str(binp), "serve"], env=env, stdout=logf, stderr=subprocess.STDOUT,
                     start_new_session=True)
    for _ in range(90):
        if ollama_tags(host):
            log(f"Ollama server up at {host} (log: {logdir / 'serve.log'})")
            return True
        time.sleep(1)
    log(f"ERROR: Ollama did not come up within 90 s; see {logdir / 'serve.log'}")
    return False


def _pull_percent(logpath):
    """Last percentage in the pull log (ollama writes \r-updated progress lines)."""
    try:
        txt = Path(logpath).read_text(errors="replace").replace("\r", "\n")
        for line in reversed(txt.splitlines()):
            m = re.search(r"(\d{1,3})%", line)
            if m:
                return f"{int(m.group(1))}%"
    except Exception:
        pass
    return None


def ensure_model(binp, host, model, force=False):
    tags = ollama_tags(host)
    names = [m.get("name") or m.get("model") for m in (tags or {}).get("models", [])]
    if model in names and not force:
        log(f"model already present: {model}")
        return True
    log(f"pulling {model} (~{model_size_gb(model):.1f} GB): progress goes to a log file, "
        "one status line per 30 s; an interrupted pull resumes on re-run")
    logdir = Path.home() / ".ollama"
    logdir.mkdir(exist_ok=True)
    logf = logdir / "pull.log"
    with open(logf, "w") as fh:
        proc = subprocess.Popen([str(binp), "pull", model],
                                env={**os.environ, "OLLAMA_HOST": host},
                                stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        deadline, last = time.time() + 4 * 3600, None
        while proc.poll() is None and time.time() < deadline:
            time.sleep(30)
            pct = _pull_percent(logf)
            if pct and pct != last:
                log(f"pull {model}: {pct}")
                last = pct
        if proc.poll() is None:
            proc.terminate()
            raise SystemExit(f"[ple] model pull exceeded 4 h; see {logf}")
    if proc.returncode != 0:
        tail = "\n".join(logf.read_text(errors="replace").replace("\r", "\n").splitlines()[-5:])
        raise SystemExit(f"[ple] ollama pull {model} failed (exit {proc.returncode}; log {logf}):\n{tail}")
    return True


def model_capabilities(binp, host, model):
    out = subprocess.run([str(binp), "show", model],
                         env={**os.environ, "OLLAMA_HOST": host},
                         capture_output=True, text=True).stdout
    if "Capabilities" not in out:
        return []
    block = out.split("Capabilities", 1)[1].split("Parameters", 1)[0]
    return [ln.strip() for ln in block.splitlines() if ln.strip()]


def ensure_tools_variant(binp, host, model):
    """Stock Ollama gemma3 templates REJECT tools ('does not support tools', HTTP 400).
    Fix: derive <model>-tools with Ollama's native Gemma function-calling
    renderer/parser (RENDERER/PARSER functiongemma: <start_function_call>call:name{args}<end_function_call>).
    The derived model reuses the same weights (no extra disk). Returns the name to use."""
    if "tools" in model_capabilities(binp, host, model):
        log(f"{model} already advertises tools; no variant needed")
        return model
    if "gemma" not in model.lower():
        log(f"WARNING: {model} does not advertise tools; only gemma models get the automatic "
            "functiongemma variant - pick a tools-capable tag if the harness needs tool calls")
        return model
    derived = f"{model}-tools"
    if "tools" in model_capabilities(binp, host, derived):
        log(f"tools-capable variant already present: {derived}")
        return derived
    mf = Path(tempfile.gettempdir()) / f"{model.replace(':', '_')}-tools.Modelfile"
    mf.write_text(f"FROM {model}\nRENDERER functiongemma\nPARSER functiongemma\n")
    rc = subprocess.run([str(binp), "create", derived, "-f", str(mf)],
                        env={**os.environ, "OLLAMA_HOST": host},
                        capture_output=True, text=True)
    mf.unlink(missing_ok=True)
    if rc.returncode != 0:
        log(f"WARNING: could not create the tools variant ({(rc.stderr or rc.stdout).strip()[:200]}); "
            f"falling back to {model} - tool calls will fail if the base lacks tools support")
        return model
    if "tools" not in model_capabilities(binp, host, derived):
        log(f"WARNING: {derived} still does not advertise tools; using {model} as-is")
        return model
    log(f"created tools-capable variant: {derived} (RENDERER/PARSER functiongemma, "
        f"native Gemma <start_function_call> format; needs Ollama >= 0.9 for the directives)")
    return derived


def pip_install(pkgs):
    base = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--quiet"]
    for extra in ([], ["--user"]):
        try:
            subprocess.run(base + extra + pkgs, check=True)
            return True
        except subprocess.CalledProcessError:
            continue
    return False


def ensure_python_deps():
    need = {"websockets": "websockets", "yaml": "pyyaml",
            "huggingface_hub": "huggingface_hub", "hf_transfer": "hf_transfer"}
    missing = [pip for mod, pip in need.items() if importlib.util.find_spec(mod) is None]
    if missing:
        log(f"installing python deps: {', '.join(missing)}")
        if not pip_install(missing):
            raise SystemExit("[ple] pip install failed; install manually and re-run with --no-deps")
    req = HERE / "requirements.txt"
    if req.is_file():
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "-r", str(req)], check=False)
    return missing


# ---------------------------------------------------------------------------
# env file handling
# ---------------------------------------------------------------------------
def env_file_candidates():
    cands = []
    for p in [os.environ.get("PLE_ENV_FILE"), DEFAULT_ENV_FILE, str(HERE / DEFAULT_ENV_FILE),
              str(Path.home() / ".config/ple" / DEFAULT_ENV_FILE)]:
        if p and Path(p).is_file():
            cands.append(Path(p))
    return cands


def find_env_file():
    cands = env_file_candidates()
    return cands[0] if cands else None


def apply_env_defaults(path):
    """Apply env-file values only for keys not already set in the environment."""
    applied = {k: v for k, v in load_env_file(path).items() if k not in os.environ}
    os.environ.update(applied)
    return applied


def write_env_file(path, updates):
    path = Path(path)
    cur = {}
    if path.is_file():
        cur.update(load_env_file(path))
    cur.update({k: str(v) for k, v in updates.items() if v is not None})
    lines = ["# written by `python local_ple.py bootstrap`; edit freely"]
    lines += [f"{k}={v}" for k, v in cur.items()]
    path.write_text("\n".join(lines) + "\n")
    return path


def resolve_hf_token(explicit=None):
    if explicit:
        return explicit
    for k in HF_TOKEN_VARS:
        if os.environ.get(k):
            return os.environ[k]
    return None


# ---------------------------------------------------------------------------
# task download (mirrors kit/eval/run.py: snapshot_download with allow_patterns)
# ---------------------------------------------------------------------------
def verify_tasks(tasks_root):
    root = Path(tasks_root)
    seen, out = set(), []
    for base in (root / "tasks", root):
        if base.is_dir():
            for d in sorted(base.iterdir()):
                if d.is_dir() and (d / "task.toml").is_file() and d.resolve() not in seen:
                    seen.add(d.resolve())
                    out.append(d)
    return sorted(out, key=lambda p: p.name)


def _expected_repo_files(repo, token, revision, patterns):
    """Files the download will fetch, for the one-line-per-minute status. Best effort."""
    try:
        import huggingface_hub
        files = huggingface_hub.HfApi().list_repo_files(
            repo_id=repo, repo_type="dataset", revision=revision,
            token=token or os.environ.get("HF_TOKEN") or None)
        if patterns:
            files = [f for f in files if any(fnmatch.fnmatch(f, p) for p in patterns)]
        return files
    except Exception:
        return None


def _snapshot_with_progress(repo, token, dest, patterns, revision, max_workers, expected):
    """snapshot_download in a worker thread; ONE plain status line per minute.

    No tqdm anywhere: huggingface_hub shows a bar per file (~33k files here), which
    is exactly what flooded and crashed the Colab frontend. Bars are disabled via
    HF_HUB_DISABLE_PROGRESS_BARS before import + disable_progress_bars() at runtime."""
    from huggingface_hub import snapshot_download
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(snapshot_download, repo_id=repo, repo_type="dataset", revision=revision,
                    local_dir=str(dest), allow_patterns=patterns,
                    token=token or os.environ.get("HF_TOKEN") or None,
                    max_workers=max_workers)
    destp = Path(dest)
    try:
        next_log = time.time() + 60            # status line cadence: 1 per minute
        while not fut.done():
            time.sleep(1)                       # cheap poll: notice completion fast
            if time.time() >= next_log:
                if expected:
                    done = sum(1 for f in expected if (destp / f).is_file())
                    log(f"tasks download: {done}/{len(expected)} files ({100 * done // len(expected)}%)")
                else:
                    n = 0
                    for root, dirs, files in os.walk(destp):
                        dirs[:] = [d for d in dirs if d != ".cache"]
                        n += len(files)
                    log(f"tasks download: {n} files so far")
                next_log = time.time() + 60
    finally:
        ex.shutdown(wait=False)
    return fut.result()


def download_tasks(repo, token, dest, ids=None, revision="main", patterns=None, max_workers=16):
    """Download tasks/<id>/ folders from the gated HF dataset (hf_transfer when available).

    Colab-proof: parallel connections, ZERO progress bars, retry loop that resumes
    (already-downloaded files are skipped), one plain status line per minute."""
    if token:
        os.environ["HF_TOKEN"] = token
    have_hft = importlib.util.find_spec("hf_transfer") is not None
    os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1" if have_hft else "0"
    import huggingface_hub
    if os.environ.get("PLE_PROGRESS") != "1":
        try:  # runtime kill-switch: works even if the module was already imported
            huggingface_hub.utils.disable_progress_bars()
        except Exception:
            pass
    if patterns is None:
        patterns = [f"tasks/{i}/**" for i in ids] if ids else ["tasks/**"]
    expected = _expected_repo_files(repo, token, revision, patterns)
    suffix = f", {len(expected)} files expected" if expected else ""
    log(f"downloading tasks from {repo} (revision={revision}, max_workers={max_workers}, "
        f"{'hf_transfer' if have_hft else 'standard'} downloader, progress bars off{suffix})")
    attempts = int(os.environ.get("PLE_DL_ATTEMPTS", "5"))
    for attempt in range(1, attempts + 1):
        try:
            _snapshot_with_progress(repo, token, dest, patterns, revision, max_workers, expected)
            break
        except Exception as e:
            low = str(e).lower()
            if any(w in low for w in ("gated", "403", "401", "not authorized", "access to this repo")):
                raise SystemExit(
                    f"[ple] {repo} is gated. Do this once:\n"
                    f"  1. open https://huggingface.co/datasets/{repo} and request access (auto-approved)\n"
                    f"  2. create a read token at https://huggingface.co/settings/tokens\n"
                    f"  3. re-run with --hf-token TOKEN (or HF_TOKEN env / local_ple.env)\n"
                    f"details: {type(e).__name__}: {e}")
            if "revision" in low or "not found" in low:
                raise SystemExit(f"[ple] download failed (bad revision?): {type(e).__name__}: {e}; "
                                 f"try --revision main")
            if attempt >= attempts:
                raise SystemExit(f"[ple] task download failed after {attempts} attempt(s): "
                                 f"{type(e).__name__}: {e}")
            wait = min(15 * attempt, 120)
            log(f"download interrupted ({type(e).__name__}: {str(e)[:200]}); retry "
                f"{attempt}/{attempts} in {wait} s (already-downloaded files are kept, so this resumes)")
            time.sleep(wait)
    return verify_tasks(dest)


def task_title(task_dir):
    im = Path(task_dir) / "instruction.md"
    if im.is_file():
        for ln in im.read_text(errors="replace").splitlines():
            s = ln.strip().lstrip("#").strip()
            if s:
                return s[:70]
    return ""


def parse_task_timeout(task_dir):
    if not tomllib:
        return None
    try:
        data = tomllib.loads((Path(task_dir) / "task.toml").read_text())
        v = data.get("agent", {}).get("timeout_sec")
        return float(v) if v else None
    except Exception:
        return None


def resolve_task_path(name):
    """Accept a path, a task id, or a bare id under the tasks dir."""
    p = Path(name)
    if p.is_dir():
        return p.resolve()
    roots = []
    for src in (os.environ.get("PLE_TASKS_DIR"), DEFAULT_TASKS_DIR, str(HERE / DEFAULT_TASKS_DIR)):
        if src:
            roots += [Path(src), Path(src) / "tasks"]
    for r in roots:
        if (r / name).is_dir():
            return (r / name).resolve()
    return None


# ---------------------------------------------------------------------------
# smoke test: the harness needs tool calls through the OpenAI-compatible API
# ---------------------------------------------------------------------------
def smoke_test(model, host, api_key="ollama"):
    base = f"http://{host}/v1"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    log(f"smoke: plain completion via {base} (the first call may load the model, be patient)")
    try:
        r = http_json(f"{base}/chat/completions", timeout=900, headers=headers, payload={
            "model": model,
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
            "max_tokens": 8})
        text = r["choices"][0]["message"].get("content") or ""
        log(f"smoke: completion ok -> {text.strip()!r}")
    except Exception as e:
        log(f"ERROR: completion failed: {type(e).__name__}: {e}")
        return False
    log("smoke: tool-call check (the harness relies on this)")
    tools = [{"type": "function", "function": {"name": "bash", "description": "Run a shell command",
                "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                               "required": ["command"]}}}]
    try:
        r = http_json(f"{base}/chat/completions", timeout=900, headers=headers, payload={
            "model": model, "max_tokens": 200,
            "messages": [{"role": "user", "content": "List the files in the current directory. Use the bash tool."}],
            "tools": tools, "tool_choice": "auto"})
        msg = r["choices"][0]["message"]
        calls = msg.get("tool_calls") or []
        if calls:
            log(f"smoke: PASS - model returned a {calls[0]['function']['name']} tool call")
            return True
        log(f"WARNING: no tool call this run (text: {str(msg.get('content'))[:120]!r}); "
            "the harness needs tool calling - retry once, or use a model/template that emits tool calls")
        return False
    except Exception as e:
        low = str(e).lower()
        if "does not support tools" in low or "tools" in low and "400" in str(e):
            log("the model rejected the tools request; re-run `bootstrap` so the functiongemma "
                "tools variant is created, or pull a tools-capable tag")
        log(f"ERROR: tool-call request failed: {type(e).__name__}: {e}")
        return False


# ---------------------------------------------------------------------------
# automated commands
# ---------------------------------------------------------------------------
def cmd_bootstrap(a):
    steps = (["deps", "ollama"] + ([] if a.no_pull else ["model pull"]) +
             ([] if (a.no_ollama or a.no_tools_variant) else ["tools variant"]) +
             ([] if a.no_tasks else ["tasks"]) + ["env file"] +
             ([] if a.no_smoke else ["smoke"]))
    cur, n = 1, len(steps)

    def step(name):
        nonlocal cur
        print(f"\n=== [{cur}/{n}] {name} ===")
        cur += 1

    env_updates, tasks_ok = {}, True
    host = a.ollama_host
    final_model = a.model          # may become <model>-tools (functiongemma) below

    if not a.no_deps:
        step("python dependencies")
        ensure_python_deps()

    binp = None
    if not a.no_ollama:
        step("Ollama install + server")
        ram = total_ram_gb()
        size_gb = model_size_gb(a.model)
        slack = ram_slack_gb(size_gb)
        if ram is not None and ram < size_gb + slack:
            log(f"WARNING: {ram:.1f} GB RAM is thin for {a.model} (~{size_gb:.1f} GB weights; "
                f"{size_gb + slack:.0f} GB+ recommended); it will run but may thrash or OOM")
        free_gb = shutil.disk_usage(str(Path.home())).free / 1e9
        if free_gb < size_gb + 3:
            log(f"WARNING: only {free_gb:.1f} GB free on {Path.home()} (~{size_gb:.0f} GB needed for the model)")
        binp = find_ollama_bin(a.ollama_bin)
        if binp:
            log(f"Ollama found at {binp}")
        else:
            binp = install_ollama()
            log(f"Ollama installed at {binp}")
            if str(binp.parent) not in os.environ.get("PATH", ""):
                os.environ["PATH"] = f"{binp.parent}:{os.environ.get('PATH', '')}"
                log(f"NOTE: add {binp.parent} to PATH in your shell profile")
        if not start_ollama_server(binp, host, a.context_length):
            raise SystemExit("[ple] bootstrap aborted: Ollama server did not start")

    if not a.no_pull and not a.no_ollama:
        step(f"model pull: {a.model}")
        ensure_model(binp, host, a.model, force=a.force_pull)

    if not a.no_ollama and not a.no_tools_variant:
        step("tools-capable model variant")
        final_model = ensure_tools_variant(binp, host, a.model)
        if final_model != a.model:
            log(f"MODEL_NAME for the harness: {final_model}")

    if not a.no_tasks:
        step(f"tasks from {a.repo}")
        token = resolve_hf_token(a.hf_token)
        if not token and a.repo == DEFAULT_TASKS_REPO:
            log("no --hf-token / HF_TOKEN found; if the repo turns out to be gated, request access "
                "at the dataset page and re-run with --hf-token TOKEN - continuing without it")
        dest = Path(a.tasks_dir)
        ids = [t.strip() for t in (a.tasks or "").split(",") if t.strip()] or None
        try:
            tdirs = download_tasks(a.repo, token, dest, ids=ids, revision=a.revision,
                                   max_workers=a.max_workers)
            log(f"downloaded {len(tdirs)} task folder(s) to {dest}")
            for d in tdirs:
                if not (d / "instruction.md").is_file():
                    log(f"WARNING: {d.name} has no instruction.md")
            tasks_ok = len(tdirs) > 0 or bool(ids)
        except SystemExit as e:
            print(e)
            tasks_ok = False
        env_updates["PLE_TASKS_DIR"] = str(dest.resolve())
        if token:
            env_updates["HF_TOKEN"] = token

    step("env file")
    env_updates.update({
        "MODEL_NAME": final_model,
        "MODEL_BASE_URL": f"http://{host}/v1",
        "MODEL_API_KEY": a.model_key or "ollama",
        "REASONING_EFFORT": a.reasoning_effort,
        "MAX_OUTPUT_TOKENS": str(a.max_output_tokens),
        "COMPACT_AT_TOKENS": str(int(a.context_length * 0.85)),
        "MAX_SECONDS": str(a.max_seconds),
        "OLLAMA_HOST": host,
    })
    envf = write_env_file(a.env_file, env_updates)
    log(f"wrote {envf}")

    if not a.no_smoke and not a.no_ollama:
        step("smoke test")
        smoke_test(final_model, host, a.model_key or "ollama")

    print(f"""
=== bootstrap summary ===
  model   : {final_model} @ http://{host}/v1 (Ollama, OpenAI-compatible)""" +
          (f"\n           (tools-capable variant of {a.model})" if final_model != a.model else "") + f"""
  env     : {envf}
  tasks   : {a.tasks_dir} ({len(verify_tasks(a.tasks_dir))} task folders)""" +
          ("" if tasks_ok else "  WARNING: task download did not complete; see the message above") + f"""
  next    : python local_ple.py tasks --list
            python local_ple.py auto <task-id-or-dir>
            python local_ple.py runall""")
    return 0 if tasks_ok else 1


def cmd_tasks(a):
    ef = find_env_file()
    if ef:
        apply_env_defaults(ef)
    root = Path(os.environ.get("PLE_TASKS_DIR") or a.tasks_dir)
    if a.download:
        token = resolve_hf_token(a.token)
        ids = [t.strip() for t in (a.tasks or "").split(",") if t.strip()] or None
        download_tasks(a.repo, token, root, ids=ids, revision=a.revision, max_workers=a.max_workers)
    tdirs = verify_tasks(root)
    if not tdirs:
        print(f"[ple] no task folders under {root}; run `python local_ple.py bootstrap` "
              f"(or `tasks --download --hf-token TOKEN`)")
        return 1
    print(f"{len(tdirs)} task(s) in {root}:\n")
    print(f"{'id':38} {'timeout':>8}  title")
    for d in tdirs:
        to = parse_task_timeout(d)
        print(f"{d.name:38} {str(int(to)) + 's' if to else '-':>8}  {task_title(d)}")
    return 0


def cmd_smoke(a):
    ef = find_env_file()
    if ef:
        apply_env_defaults(ef)
    host = a.ollama_host or os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST)
    model = a.model or os.environ.get("MODEL_NAME", DEFAULT_MODEL)
    key = os.environ.get("MODEL_API_KEY", "ollama")
    if not ollama_tags(host):
        raise SystemExit(f"[ple] Ollama is not serving at {host}; start it (ollama serve) or run bootstrap")
    return 0 if smoke_test(model, host, key) else 1


def cmd_status(a):
    ef = find_env_file()
    if ef:
        apply_env_defaults(ef)
    rows = []

    def check(name, ok, detail=""):
        rows.append((name, "ok" if ok else "missing", detail))

    for mod, nice in [("websockets", "websockets"), ("yaml", "pyyaml"), ("huggingface_hub", "huggingface_hub"),
                      ("hf_transfer", "hf_transfer")]:
        check(f"dep {nice}", importlib.util.find_spec(mod) is not None)
    binp = find_ollama_bin()
    check("ollama binary", binp is not None, str(binp) if binp else "not found (bootstrap installs it)")
    host = a.ollama_host or os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST)
    tags = ollama_tags(host)
    check("ollama server", tags is not None, f"http://{host} ({ollama_version(host) or '?'})" if tags else f"down at http://{host}")
    model = a.model or os.environ.get("MODEL_NAME", DEFAULT_MODEL)
    names = [m.get("name") or m.get("model") for m in (tags or {}).get("models", [])]
    check(f"model {model}", model in names, "pulled" if model in names else "not pulled (bootstrap pulls it)")
    check("env file", ef is not None, str(ef) if ef else f"no {DEFAULT_ENV_FILE} found")
    if ef:
        keys = load_env_file(ef)
        for k in ("MODEL_NAME", "MODEL_BASE_URL", "MODEL_API_KEY"):
            check(f"env {k}", bool(keys.get(k)), keys.get(k, ""))
    troot = Path(os.environ.get("PLE_TASKS_DIR") or a.tasks_dir)
    tdirs = verify_tasks(troot)
    check("tasks", bool(tdirs), f"{len(tdirs)} task folders in {troot}")
    ram = total_ram_gb()
    size_gb = model_size_gb(model)
    if ram is not None:
        slack = ram_slack_gb(size_gb)
        check("ram", ram >= size_gb + slack, f"{ram:.1f} GB (~{size_gb + slack:.0f} GB+ recommended)")
    free_gb = shutil.disk_usage(str(Path.home())).free / 1e9
    check("disk", free_gb > 5, f"{free_gb:.1f} GB free for models")

    print(f"local_ple status  (python {sys.version.split()[0]}, {platform.system()} {platform.machine()})")
    for name, state, detail in rows:
        print(f"  [{'ok ' if state == 'ok' else '!! '}] {name:22} {detail}")
    if all(r[1] == "ok" for r in rows):
        print("\n  ready: python local_ple.py auto <task-id-or-dir>   |   python local_ple.py runall")
    return 0 if all(r[1] == "ok" for r in rows) else 1


def cmd_runall(a):
    ef = find_env_file()
    if ef:
        apply_env_defaults(ef)
    root = Path(os.environ.get("PLE_TASKS_DIR") or a.tasks_dir)
    tdirs = verify_tasks(root)
    if a.tasks:
        want = {t.strip() for t in a.tasks.split(",") if t.strip()}
        tdirs = [d for d in tdirs if d.name in want]
    if not tdirs:
        raise SystemExit(f"[ple] no task folders under {root}; run `python local_ple.py bootstrap` first")
    workroot = Path(a.workdir)
    print(f"[ple] {len(tdirs)} task(s) from {root}; workdirs under {workroot}")
    summary = []
    for d in tdirs:
        timeout = a.timeout or parse_task_timeout(d) or \
                  (float(os.environ["MAX_SECONDS"]) if os.environ.get("MAX_SECONDS") else 21600)
        wd = workroot / d.name
        cmd = [sys.executable, str(HERE / "local_ple.py"), "auto", str(d),
               "--workdir", str(wd), "--timeout", str(timeout)]
        if a.phase:
            cmd += ["--phase", a.phase]
        if a.no_plan:
            cmd.append("--no-plan")
        if a.no_audit:
            cmd.append("--no-audit")
        print(f"\n=== runall: {d.name} (timeout {int(timeout)}s) ===")
        if a.dry_run:
            print("  (dry run)", " ".join(cmd))
            summary.append({"task": d.name, "exit_code": None, "verdict": "dry-run"})
            continue
        wd.mkdir(parents=True, exist_ok=True)
        logf = open(wd / "runall.log", "w")
        rc = subprocess.run(cmd, stdout=logf, stderr=subprocess.STDOUT).returncode
        verdict = {0: "clean", 2: "ended non-clean"}.get(rc, f"failed (exit {rc}); see {wd / 'runall.log'}")
        print(f"[ple] {d.name}: {verdict}")
        summary.append({"task": d.name, "exit_code": rc, "verdict": verdict, "workdir": str(wd)})
        if rc != 0 and a.stop_on_fail:
            print("[ple] --stop-on-fail: stopping here")
            break
    out = workroot / "runall_summary.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, indent=2))
    print(f"\n[ple] summary written to {out}")
    if a.dry_run:
        return 0
    clean = sum(1 for s in summary if s.get("exit_code") == 0)
    print(f"[ple] {clean}/{len(summary)} task(s) ended clean")
    return 0 if clean == len(summary) and summary else 1


# ---------------------------------------------------------------------------
# evaluator-protocol core (unchanged) + integrated pipeline
# ---------------------------------------------------------------------------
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
    if websockets is None:
        raise SystemExit("websockets is not installed: run `python local_ple.py bootstrap` or pip install websockets")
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
    else:
        ef = find_env_file()
        if ef:
            apply_env_defaults(ef)
            log(f"env defaults from {ef}")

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

    task_dir = Path(a.task_dir)
    if not task_dir.is_dir():
        resolved = resolve_task_path(a.task_dir)
        if resolved is None:
            raise SystemExit(f"task directory does not exist: {a.task_dir} (also looked under "
                             f"PLE_TASKS_DIR / {DEFAULT_TASKS_DIR}); run `bootstrap` or pass a task dir")
        task_dir = resolved
        log(f"task resolved to {task_dir}")
    task_dir = task_dir.resolve()

    # timeout precedence: --timeout flag > task.toml [agent].timeout_sec > env MAX_SECONDS > 21600
    timeout = a.timeout or parse_task_timeout(task_dir) or \
        (float(os.environ["MAX_SECONDS"]) if os.environ.get("MAX_SECONDS") else None)
    if timeout:
        os.environ["MAX_SECONDS"] = str(timeout)

    cfg = Config.load(a.config) if a.config else config_from_env()
    if timeout:
        cfg.max_seconds = timeout
    if a.required_file:
        cfg.required_files = list(a.required_file)
    if a.deliverable:
        cfg.deliverables = list(a.deliverable)
    if a.max_cost is not None:
        cfg.max_cost_usd = a.max_cost
    if a.max_tokens is not None:
        cfg.max_tokens = a.max_tokens

    if not cfg.model or cfg.model == "unset":
        raise SystemExit("missing model: set --model-name or MODEL_NAME (or run `bootstrap` to write local_ple.env)")
    if not cfg.required_files:
        print("[ple] warning: no --required-file/config required_files; manifest validation is limited")
    workdir = Path(a.workdir).resolve()
    try:
        report = run_task(cfg, task_dir, workdir, phase=a.phase,
                          plan=not a.no_plan, audit=not a.no_audit)
    except LLMError as e:
        raise SystemExit(f"model access failed: {e}") from e
    print(json.dumps(report, indent=2))
    return 0 if report.get("stop_reason") == "clean" else 2


def main(argv=None):
    ap = argparse.ArgumentParser(description="Local PLE runner with integrated NONE automation",
                                 epilog="automation: bootstrap | status | tasks | smoke | auto | runall")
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
    q.add_argument("task_dir", help="task folder, or a task id resolved under PLE_TASKS_DIR/ple-tasks")
    q.add_argument("--workdir", default="./ple-work")
    q.add_argument("--config", help="NONE config.json; otherwise use environment settings")
    q.add_argument("--timeout", type=float, default=None,
                   help="seconds; default: task.toml [agent].timeout_sec, else MAX_SECONDS, else 21600")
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

    # Fully automated bootstrap.
    q = sp.add_parser("bootstrap", help="install deps + Ollama, pull the model, download tasks, write the env file")
    q.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama tag (default {DEFAULT_MODEL})")
    q.add_argument("--ollama-host", default=DEFAULT_OLLAMA_HOST)
    q.add_argument("--ollama-bin", help="path to an existing ollama binary")
    q.add_argument("--no-ollama", action="store_true", help="skip install/serve (use a remote Ollama via --ollama-host)")
    q.add_argument("--no-pull", action="store_true", help="skip the model pull")
    q.add_argument("--no-tools-variant", action="store_true",
                   help="skip deriving the <model>-tools (functiongemma) variant")
    q.add_argument("--force-pull", action="store_true", help="re-pull even if the model is present")
    q.add_argument("--hf-token", help="Hugging Face token with dataset read access (or set HF_TOKEN)")
    q.add_argument("--repo", default=DEFAULT_TASKS_REPO, help="tasks dataset repo")
    q.add_argument("--revision", default="main")
    q.add_argument("--max-workers", type=int, default=16,
                   help="parallel connections for the tasks download (default 16; use 8 on flaky networks)")
    q.add_argument("--tasks", default="", help="comma-separated task ids (default: all 29 dev tasks)")
    q.add_argument("--tasks-dir", default=DEFAULT_TASKS_DIR)
    q.add_argument("--no-tasks", action="store_true", help="skip the task download")
    q.add_argument("--env-file", default=DEFAULT_ENV_FILE)
    q.add_argument("--no-smoke", action="store_true", help="skip the tool-call smoke test")
    q.add_argument("--no-deps", action="store_true", help="skip python dependency installation")
    q.add_argument("--context-length", type=int, default=32768, help="Ollama context window (COMPACT_AT follows)")
    q.add_argument("--max-output-tokens", type=int, default=16000)
    q.add_argument("--max-seconds", type=int, default=21600, help="per-task pipeline timeout")
    q.add_argument("--reasoning-effort", default="none",
                   help="sent as reasoning_effort; 'none' because Ollama does not use it")
    q.add_argument("--model-key", help="API key value written as MODEL_API_KEY (default: ollama)")

    q = sp.add_parser("tasks", help="list or download the PLE dev tasks")
    q.add_argument("--list", action="store_true", help="list local task folders (default)")
    q.add_argument("--download", action="store_true")
    q.add_argument("--tasks-dir", default=DEFAULT_TASKS_DIR)
    q.add_argument("--repo", default=DEFAULT_TASKS_REPO)
    q.add_argument("--revision", default="main")
    q.add_argument("--max-workers", type=int, default=16,
                   help="parallel connections for the tasks download")
    q.add_argument("--tasks", default="", help="comma-separated task ids to limit to")
    q.add_argument("--token", help="HF token (or HF_TOKEN env / local_ple.env)")

    q = sp.add_parser("smoke", help="check the model serves + returns tool calls")
    q.add_argument("--model")
    q.add_argument("--ollama-host")

    q = sp.add_parser("status", help="what is installed / running / downloaded")
    q.add_argument("--model")
    q.add_argument("--ollama-host")
    q.add_argument("--tasks-dir", default=DEFAULT_TASKS_DIR)

    q = sp.add_parser("runall", help="run the auto pipeline over every downloaded task")
    q.add_argument("--tasks-dir", default=DEFAULT_TASKS_DIR)
    q.add_argument("--tasks", default="", help="comma-separated task ids to limit to")
    q.add_argument("--workdir", default="./ple-work")
    q.add_argument("--timeout", type=float, default=None, help="override every per-task timeout")
    q.add_argument("--phase", default="design")
    q.add_argument("--no-plan", action="store_true")
    q.add_argument("--no-audit", action="store_true")
    q.add_argument("--stop-on-fail", action="store_true")
    q.add_argument("--dry-run", action="store_true")

    a = ap.parse_args(argv)
    if a.cmd == "auto":
        return cmd_auto(a)
    if a.cmd == "bootstrap":
        return cmd_bootstrap(a)
    if a.cmd == "tasks":
        return cmd_tasks(a)
    if a.cmd == "smoke":
        return cmd_smoke(a)
    if a.cmd == "status":
        return cmd_status(a)
    if a.cmd == "runall":
        return cmd_runall(a)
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
