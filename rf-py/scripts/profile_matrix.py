"""Profile robustness matrix, outside Nix: framework versions x Python versions x host CPU
count, every level, per-component hashes of the profile probes (reprobench/subjects/profile-probes).

An rf-py test: it checks rf-py's framework profiles (rfpy.profiles + the SDK), so it lives here;
reprobench keeps the hermetic, language-agnostic runs of the same probes.

It checks what the profiles claim, independent of how the environment is built (uv envs
here; the hermetic runs are the reprobench specs examples/profile_matrix_*_cpu.json).
Each cell is (group, version stack, python). Per cell, the runs:
  none          x2 (32 cpus)          the probe is sensitive: global-RNG components differ
  seeded        x2 (32) + 1 (8)       same host -> identical; another CPU count may change floats
  pinned        (8) (16) (32) x2      seeded + threads = 8: identical on every host with >= 8 CPUs
  deterministic x2 (32)               identical repeats (GPU kernels), host threads
  serial        (32) + (1)            identical on any CPU count
The env of a level is what rf-py bakes (rfpy.profiles.resolve) plus the seed binding;
the SDK is rf-py-sdk from the repository (rf-py/sdk/src).

usage: profile_matrix.py run [--workers N] [--only GROUP]  then  profile_matrix.py report
       PROFILE_MATRIX_WORK  work dir: uv cache and Pythons, outputs (default /tmp/profile-matrix;
                            keep it on a local disk)
Needs uv and taskset; worker k uses CPUs 32k..32k+31 (GPU cells: 8 CPUs).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get("PROFILE_MATRIX_WORK", "/tmp/profile-matrix"))
# the probes' TMPDIR must be short: multiprocessing puts AF_UNIX sockets there (108-byte limit);
# with a long TMPDIR, DataLoader workers hang silently
PROBE_TMP = Path(os.environ.get("PROFILE_MATRIX_TMP", "/tmp/pm-tmp"))
OUT = WORK / "out"
PROBE_SRCS = [ROOT / "reprobench/subjects/profile-probes" / g / "src"
              for g in ("classical", "torch", "tensorflow", "jax", "torch-gpu", "tensorflow-gpu", "jax-gpu", "xgboost-gpu")]
GPU = os.environ.get("PROFILE_MATRIX_GPU", "1")    # GPU cells run on this device only
COMBO_SRC = Path(__file__).resolve().parent / "profile_matrix_combo"
SDK = ROOT / "rf-py/sdk/src"
RFPY = ROOT / "rf-py/src"
TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
# CUDA 12.6 builds: the last CUDA line with Volta (sm70, V100) kernels in PyTorch's wheels
TORCH_CUDA_INDEX = "https://download.pytorch.org/whl/cu126"

sys.path.insert(0, str(RFPY))
from rfpy import profiles  # noqa: E402

FW = {
    "torch_gpu": ["numpy", "torch"],
    "tensorflow_gpu": ["keras", "numpy", "tensorflow"],
    "jax_gpu": ["jax", "numpy"],
    "xgboost_gpu": ["cupy", "numpy", "sklearn", "xgboost"],
    "classical": ["lightgbm", "numpy", "onnxruntime", "sklearn", "xgboost"],
    "torch": ["numpy", "torch", "transformers"],
    "tensorflow": ["keras", "numpy", "tensorflow"],
    "jax": ["jax", "numpy"],
    "combo": ["jax", "keras", "numpy", "tensorflow", "torch", "transformers"],
}

CELLS = [
    ("torch_gpu", "2.9", "3.12", ["torch==2.9.1", "numpy"]),
    ("torch_gpu", "2.6", "3.12", ["torch==2.6.0", "numpy"]),
    # Volta (sm70): cuDNN 9.11 dropped it (9.10.2.21 is the last), xgboost 3.3 dropped it (3.2.0)
    ("tensorflow_gpu", "2.21", "3.12", ["tensorflow[and-cuda]==2.21.0", "nvidia-cudnn-cu12<9.11"]),
    ("jax_gpu", "new", "3.12", ["jax[cuda12]", "nvidia-cudnn-cu12<9.11"]),
    ("xgboost_gpu", "3.2", "3.12", ["xgboost==3.2.0", "cupy-cuda12x[ctk]", "scikit-learn", "numpy"]),
    ("classical", "old", "3.10", ["numpy==1.26.4", "scikit-learn==1.3.2", "xgboost==1.7.6", "lightgbm==3.3.5", "onnx==1.16.2", "onnxruntime==1.19.2"]),
    ("classical", "mid", "3.11", ["numpy==2.0.2", "scikit-learn==1.5.2", "xgboost==2.1.4", "lightgbm==4.5.0", "onnx==1.17.0", "onnxruntime==1.20.1"]),
    ("classical", "new", "3.12", ["numpy", "scikit-learn", "xgboost-cpu", "lightgbm", "onnx", "onnxruntime"]),
    ("classical", "new", "3.13", ["numpy", "scikit-learn", "xgboost-cpu", "lightgbm", "onnx", "onnxruntime"]),
    ("torch", "2.4", "3.10", ["torch==2.4.1", "numpy<2", "transformers==4.44.2"]),
    ("torch", "2.6", "3.12", ["torch==2.6.0", "numpy", "transformers==4.50.0"]),
    ("torch", "2.9", "3.12", ["torch==2.9.1", "numpy", "transformers"]),
    ("torch", "2.9", "3.13", ["torch==2.9.1", "numpy", "transformers"]),
    ("tensorflow", "2.16", "3.10", ["tensorflow-cpu==2.16.2"]),
    ("tensorflow", "2.18", "3.12", ["tensorflow-cpu==2.18.1"]),
    ("tensorflow", "2.21", "3.12", ["tensorflow-cpu==2.21.0"]),
    ("tensorflow", "2.21", "3.13", ["tensorflow-cpu==2.21.0"]),
    ("jax", "0.4", "3.10", ["jax==0.4.30", "jaxlib==0.4.30"]),
    ("jax", "0.5", "3.12", ["jax==0.5.3"]),
    ("jax", "new", "3.12", ["jax"]),
    ("jax", "new", "3.13", ["jax"]),
    ("combo", "new", "3.12", ["torch==2.9.1", "transformers", "tensorflow-cpu==2.21.0", "jax", "numpy"]),
]

# GPU cells: host threads don't matter for the device part; two repeats per level
GPU_RUNS = [(lvl, 8, rep) for lvl in ("none", "seeded", "pinned", "deterministic", "serial") for rep in (1, 2)]
RUNS = [("none", 32, 1), ("none", 32, 2), ("seeded", 32, 1), ("seeded", 32, 2), ("seeded", 8, 1),
        ("pinned", 8, 1), ("pinned", 16, 1), ("pinned", 32, 1), ("pinned", 32, 2),
        ("deterministic", 32, 1), ("deterministic", 32, 2), ("serial", 32, 1), ("serial", 1, 1)]


def uv_env() -> dict:
    return {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"),
            "UV_CACHE_DIR": str(WORK / "uvcache"), "UV_PYTHON_INSTALL_DIR": str(WORK / "uvpython"),
            "UV_NO_CONFIG": "1", "UV_LINK_MODE": "copy", "TMPDIR": str(WORK / "tmp")}


def cell_python(group, stack, py, pkgs) -> str:
    """The interpreter of the cell's (cached) uv environment."""
    cmd = ["uv", "run", "-q", "--no-project", "--python", py, "--python-preference", "only-managed"]
    for p in pkgs:
        cmd += ["--with", p]
    if group in ("torch", "combo"):
        cmd += ["--index", f"pytorch={TORCH_INDEX}"]
    if group == "torch_gpu":
        cmd += ["--index", f"pytorch={TORCH_CUDA_INDEX}"]
    cmd += ["python", "-c", "import sys; print(sys.executable)"]
    r = subprocess.run(cmd, env=uv_env(), capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-1500:])
    return r.stdout.strip().splitlines()[-1]


# matrix level -> (profile level, threads); "pinned" is `seeded` with a fixed thread count
PROFILES = {"none": ("none", "host"), "seeded": ("seeded", "host"), "pinned": ("seeded", 8),
            "deterministic": ("deterministic", "host"), "serial": ("serial", "host")}


def one_run(python, group, level, cpus, rep, cpuset, outdir) -> dict:
    prof = profiles.resolve(FW[group], *PROFILES[level])
    PROBE_TMP.mkdir(parents=True, exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(PROBE_TMP), "TMPDIR": str(PROBE_TMP),
           "PYTHONPATH": ":".join(str(p) for p in [SDK, *PROBE_SRCS, COMBO_SRC]),
           "TF_CPP_MIN_LOG_LEVEL": "3",
           **({"CUDA_VISIBLE_DEVICES": GPU} if group.endswith("_gpu") else {"CUDA_VISIBLE_DEVICES": "", "JAX_PLATFORMS": "cpu"}),
           "RF_SEED_SOURCE": "arg:--seed", "RF_SEED_DEFAULT": "0", **prof["env"]}
    if group == "tensorflow_gpu":
        # TF 2.21's library search path lacks nvidia/cusolver/lib (pip `tensorflow[and-cuda]`)
        import glob
        env["LD_LIBRARY_PATH"] = ":".join(glob.glob(str(Path(python).parent.parent / "lib/python3*/site-packages/nvidia/cusolver/lib")))
    cores = cpuset[:cpus]
    out = outdir / f"{level}-{cpus}cpu-r{rep}"
    code = (f"import sys; sys.argv[0] = 'probe'; from probe_{group}.levels import run_{level}; run_{level}()")
    t0 = time.time()
    r = subprocess.run(["taskset", "-c", ",".join(map(str, cores)), python, "-c", code, "--seed", "3",
                        "--output-dir", str(out)], env=env, capture_output=True, text=True, timeout=1800)
    rec = {"level": level, "cpus": cpus, "rep": rep, "seconds": round(time.time() - t0, 1), "rc": r.returncode}
    if r.returncode == 0:
        probe = json.loads((out / "probe.json").read_text())
        rep_ = probe["profile"]
        rec.update(hashes=probe["hashes"], metrics=probe["metrics"], caveats=rep_.get("caveats", []),
                   actions=rep_.get("by_framework", {}), versions=(rep_.get("state") or {}).get("versions"))
    else:
        rec["stderr"] = r.stderr.strip()[-2000:]
    return rec


def run_cell(cell, cpuset) -> dict:
    group, stack, py, pkgs = cell
    name = f"{group}-{stack}-py{py}"
    outdir = OUT / name
    res = {"cell": name, "group": group, "stack": stack, "python": py, "pkgs": pkgs, "runs": []}
    try:
        python = cell_python(group, stack, py, pkgs)
        res["versions"] = subprocess.run([python, "-c", (
            "import importlib.metadata as m, json, sys; names=['numpy','scikit-learn','xgboost','xgboost-cpu','lightgbm','onnxruntime',"
            "'torch','transformers','tensorflow-cpu','keras','jax','jaxlib']; v={}\n"
            "for n in names:\n try: v[n]=m.version(n)\n except Exception: pass\n"
            "v['python']=sys.version.split()[0]; print(json.dumps(v))")], capture_output=True, text=True).stdout.strip()
        for level, cpus, rep in (GPU_RUNS if group.endswith("_gpu") else RUNS):
            res["runs"].append(one_run(python, group, level, cpus, rep, cpuset, outdir))
    except Exception as e:  # environment could not be created
        res["error"] = str(e)
    with open(OUT / "results.jsonl", "a") as f:
        f.write(json.dumps(res) + "\n")
    print(f"done {name}: {'ERROR ' + res['error'][:200] if 'error' in res else str(len(res['runs'])) + ' runs'}", flush=True)
    return res


def cmd_run(workers: int, only: str | None) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (WORK / "tmp").mkdir(parents=True, exist_ok=True)
    cells = [c for c in CELLS if not only or c[0] == only]
    cpusets = [list(range(32 * k, 32 * k + 32)) for k in range(workers)]  # hosts with up to 32 CPUs
    with ThreadPoolExecutor(workers) as pool:
        # one worker per cpuset; cells handed out in order
        queue = list(cells)
        def worker(k):
            while True:
                try:
                    cell = queue.pop(0)
                except IndexError:
                    return
                run_cell(cell, cpusets[k])
        list(pool.map(worker, range(workers)))


def verdicts(res) -> dict:
    runs = {(r["level"], r["cpus"], r["rep"]): r for r in res["runs"]}
    def same(a, b, comp):
        ra, rb = runs.get(a), runs.get(b)
        if not ra or not rb or ra["rc"] or rb["rc"]:
            return None
        return ra["hashes"][comp] == rb["hashes"][comp]
    comps = sorted(next((r["hashes"] for r in res["runs"] if r["rc"] == 0), {}))
    group_is_gpu = res["group"].endswith("_gpu")
    v = {}
    for c in comps:
        v[c] = {
            "none_varies": same(("none", 32, 1), ("none", 32, 2), c) is False,
            "seeded_repeat": same(("seeded", 32, 1), ("seeded", 32, 2), c),
            "seeded_host": same(("seeded", 32, 1), ("seeded", 8, 1), c),
            "pinned_hosts": all(same(("pinned", 8, 1), b, c) for b in (("pinned", 16, 1), ("pinned", 32, 1), ("pinned", 32, 2))),
            "deterministic_repeat": same(("deterministic", 32, 1), ("deterministic", 32, 2), c),
            "serial_any_host": same(("serial", 32, 1), ("serial", 1, 1), c),
        }
        if group_is_gpu:
            v[c] = {f"{lvl}_repeat": same((lvl, 8, 1), (lvl, 8, 2), c) for lvl in ("none", "seeded", "pinned", "deterministic", "serial")}
    return v


def cmd_report() -> None:
    rows = [json.loads(line) for line in (OUT / "results.jsonl").read_text().splitlines() if line.strip()]
    for res in rows:
        print(f"\n## {res['cell']}  {res.get('versions', '')}")
        if "error" in res:
            print("  ENV ERROR:", res["error"][-600:])
            continue
        for r in res["runs"]:
            if r["rc"]:
                print(f"  RUN FAILED {r['level']} {r['cpus']}cpu r{r['rep']}: {r.get('stderr', '')[-600:]}")
        caveats = sorted({c for r in res["runs"] if r["rc"] == 0 and r["level"] != "none" for c in r["caveats"]})
        if caveats:
            print("  caveats:", caveats)
        skipped = sorted({a for r in res["runs"] if r["rc"] == 0 and r["level"] == "serial"
                          for acts in r["actions"].values() for a in acts if not a.endswith(": applied")})
        if skipped:
            print("  not applied at serial:", skipped)
        secs = {}
        for r in res["runs"]:
            if r["rc"] == 0 and r["cpus"] == max(x["cpus"] for x in res["runs"]):
                secs.setdefault(r["level"], r["seconds"])
        print("  seconds:", ", ".join(f"{k} {v}" for k, v in secs.items()))
        flag = lambda x: "-" if x is None else ("yes" if x else "NO")
        for comp, v in verdicts(res).items():
            print(f"  {comp:16} " + " | ".join(f"{k} {flag(x)}" for k, x in v.items()))

if __name__ == "__main__":
    if sys.argv[1] == "run":
        args = sys.argv[2:]
        workers = int(args[args.index("--workers") + 1]) if "--workers" in args else 3
        only = args[args.index("--only") + 1] if "--only" in args else None
        cmd_run(workers, only)
    else:
        cmd_report()
