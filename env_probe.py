#!/usr/bin/env python3
"""Find the Python interpreter and the data libraries for the current project.

Run with any python3. Prints 20 lines or fewer. Does not install or change anything.
"""
import json
import os
import shutil
import subprocess
import sys

PACKAGES = ["numpy", "polars", "duckdb", "pyarrow", "numba", "torch", "jax", "orjson", "msgspec"]

CHECK = r"""
import json, platform, importlib.util as u, importlib.metadata as m
out = {}
for p in %r:
    try:
        found = u.find_spec(p) is not None
    except Exception:
        found = False
    if found:
        try:
            out[p] = m.version(p)
        except Exception:
            out[p] = "?"
print(json.dumps({"py": platform.python_version(), "machine": platform.machine(), "pk": out}))
""" % (PACKAGES,)

BLAS = r"""
import json, numpy as np
try:
    c = np.show_config(mode="dicts")
    b = c.get("Build Dependencies", {}).get("blas", {})
    s = c.get("SIMD Extensions", {})
    print(json.dumps({"blas": "%s %s" % (b.get("name", "unknown"), b.get("version", "")),
                      "simd": ",".join(s.get("found", [])[:8])}))
except Exception as e:
    print(json.dumps({"blas": "unknown (%s)" % type(e).__name__, "simd": ""}))
"""

TORCH = r"""
import torch
r = []
if torch.cuda.is_available():
    r.append("ROCm" if getattr(torch.version, "hip", None) else "CUDA")
mps = getattr(torch.backends, "mps", None)
if mps is not None and mps.is_available():
    r.append("MPS")
print(",".join(r) or "none")
"""

NUMBA = r"""
import numpy as np, numba
@numba.njit(cache=False)
def f(a):
    t = 0.0
    for x in a:
        t += x
    return t
assert f(np.arange(10.0)) == 45.0
print("ok")
"""

JAX = r"""
import jax
print(",".join(sorted({d.platform for d in jax.devices()})))
"""


def run(py, code, timeout=60, env=None):
    try:
        res = subprocess.run([py, "-c", code], capture_output=True, text=True, timeout=timeout,
                             env=dict(os.environ, **env) if env else None)
    except Exception as exc:
        return None, type(exc).__name__
    if res.returncode != 0:
        return None, (res.stderr.strip().splitlines() or ["error"])[-1][:120]
    return res.stdout.strip(), None


def find_python():
    cwd = os.getcwd()
    env = os.environ.get("VIRTUAL_ENV")
    if env and os.access(os.path.join(env, "bin", "python"), os.X_OK):
        return os.path.join(env, "bin", "python"), "VIRTUAL_ENV"
    d = cwd
    for _ in range(8):
        cand = os.path.join(d, ".venv", "bin", "python")
        if os.access(cand, os.X_OK):
            return (os.path.join(".venv", "bin", "python") if d == cwd else cand), ".venv"
        if os.path.exists(os.path.join(d, ".git")) or os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    env = os.environ.get("CONDA_PREFIX")
    if env and os.access(os.path.join(env, "bin", "python"), os.X_OK):
        return os.path.join(env, "bin", "python"), "conda"
    return shutil.which("python3") or sys.executable, "system"


def main():
    py, source = find_python()
    print("PY=%s   (source: %s)" % (py, source))
    out, err = run(py, CHECK)
    if out is None:
        print("error: the interpreter did not run (%s)" % err)
        return 1
    info = json.loads(out)
    pk = info["pk"]
    try:
        threads = len(os.sched_getaffinity(0))
    except Exception:
        threads = os.cpu_count() or 1
    print("python %s | machine %s | cpu threads %d" % (info["py"], info["machine"], threads))
    print("installed: " + (", ".join("%s %s" % (p, pk[p]) for p in PACKAGES if p in pk) or "none of the checked packages"))
    missing = [p for p in PACKAGES if p not in pk]
    if missing:
        print("missing: " + ", ".join(missing))
    if "numpy" in pk:
        out, err = run(py, BLAS)
        if out:
            b = json.loads(out)
            print("blas: %s | simd: %s" % (b["blas"].strip(), b["simd"] or "unknown"))
    if "numba" in pk and not os.environ.get("NUMBA_CPU_NAME"):
        out, err = run(py, NUMBA)
        if out != "ok":
            out, err = run(py, NUMBA, env={"NUMBA_CPU_NAME": "generic"})
            if out == "ok":
                print("numba: crashes with the default CPU model. Set NUMBA_CPU_NAME=generic for each script that uses numba.")
            else:
                print("numba: does not work on this computer. Do not use it.")
    gpu = []
    if "torch" in pk:
        out, err = run(py, TORCH, 120)
        gpu.append("torch: %s" % (out if out is not None else "check failed (%s)" % err))
    if "jax" in pk:
        out, err = run(py, JAX, 120)
        gpu.append("jax: %s" % (out if out is not None else "check failed (%s)" % err))
    print("gpu: " + (" | ".join(gpu) if gpu else "not checked (torch and jax are not installed)"))
    tables = next((p for p in ("polars", "duckdb") if p in pk), "standard library csv/json")
    parquet = next((p for p in ("polars", "duckdb", "pyarrow") if p in pk), None)
    fast_json = next((p for p in ("orjson", "msgspec") if p in pk), "standard library json")
    print("use for tables: %s | parquet: %s | json: %s | arrays: %s" % (
        tables, parquet or "no reader (install polars, duckdb or pyarrow)", fast_json,
        "numpy" if "numpy" in pk else "no numpy"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
