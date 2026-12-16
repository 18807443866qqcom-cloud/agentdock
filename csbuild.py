"""Local C# compile/run helper using Unity's bundled Mono + Roslyn compiler.

No Unity Editor launch, no NuGet, no network. Pure deterministic local verification.
"""
import os
import subprocess
from pathlib import Path

DEFAULT_UNITY_DATA = Path(r"D:\Unity\Editors\2022.3.62f2\Editor\Data")


def unity_data_dir():
    env = os.environ.get("UNITY_DATA")
    if env:
        return Path(env)
    return DEFAULT_UNITY_DATA


def locate():
    data = unity_data_dir()
    mono = data / "MonoBleedingEdge" / "bin" / "mono.exe"
    compiler = data / "MonoBleedingEdge" / "lib" / "mono" / "4.5" / ("cs" + "c.exe")
    return {"mono": mono, "compiler": compiler, "ok": mono.is_file() and compiler.is_file()}


def available():
    return locate()["ok"]


def compile_files(files, out_exe, timeout=90, target="exe"):
    loc = locate()
    if not loc["ok"]:
        return {"ok": False, "rc": -1, "stdout": "", "stderr": "mono compiler not available", "cmd": []}
    out_exe = Path(out_exe)
    out_exe.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(loc["mono"]), str(loc["compiler"]), "-nologo", "-target:" + target,
           "-out:" + str(out_exe)] + [str(f) for f in files]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, encoding="utf-8", errors="replace")
        return {"ok": p.returncode == 0, "rc": p.returncode,
                "stdout": (p.stdout or "")[-4000:], "stderr": (p.stderr or "")[-4000:], "cmd": cmd}
    except subprocess.TimeoutExpired:
        return {"ok": False, "rc": 124, "stdout": "", "stderr": "compile timeout", "cmd": cmd}


def run_exe(exe, timeout=60, args=()):
    loc = locate()
    if not loc["ok"]:
        return {"ok": False, "rc": -1, "stdout": "", "stderr": "mono runtime not available"}
    cmd = [str(loc["mono"]), str(exe)] + [str(a) for a in args]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, encoding="utf-8", errors="replace")
        return {"ok": p.returncode == 0, "rc": p.returncode,
                "stdout": (p.stdout or "")[-8000:], "stderr": (p.stderr or "")[-4000:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "rc": 124, "stdout": "", "stderr": "run timeout"}
