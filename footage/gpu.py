"""Optional NVIDIA support for the desktop app.

The installer includes the small, processor-only PyTorch. If the computer has an NVIDIA card, the
larger version is downloaded to its own folder, and is used from there.
"""
import os
import re
import shutil
import subprocess
import sys

from . import config

INDEX = "https://download.pytorch.org/whl/cu126"
VERSIONS = ("torch==2.14.1", "torchvision==0.29.1")


def folder():
    return config.HOME / "gpu"


def use():
    """Prefer the NVIDIA version when it's installed. Call before PyTorch is imported."""
    if os.environ.get("FOOTAGE_APP") and (folder() / "ready").exists():
        sys.path.insert(0, str(folder()))


def card():
    exe = shutil.which("nvidia-smi") or os.path.expandvars(r"%SystemRoot%\System32\nvidia-smi.exe")
    try:
        r = subprocess.run([exe, "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


def wanted():
    return bool(os.environ.get("FOOTAGE_APP")) and not (folder() / "ready").exists() and not (config.HOME / "gpu-failed").exists() and bool(card())


def install(keep=False):
    """Returns True if the card works. Otherwise the app keeps using the processor."""
    part = config.HOME / "gpu.part"
    shutil.rmtree(part, ignore_errors=True)
    p = subprocess.Popen([sys.executable, "-m", "pip", "install", "--no-deps", "--no-cache-dir", "--no-compile", "--disable-pip-version-check",
                          "--progress-bar", "raw", "--target", str(part), "--index-url", INDEX, *VERSIONS],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf8", errors="replace")
    last = None
    for line in p.stdout:
        m = re.match(r"Progress (\d+) of (\d+)", line)
        now = f"Downloading graphics card support: {int(m[1]) * 100 // max(1, int(m[2]))}%" if m and int(m[2]) > 50e6 else None if m else line.strip()
        if now and now != last:
            print(now, flush=True)
            last = now
    ok = p.wait() == 0
    if ok:
        code = f"import sys; sys.path.insert(0, {str(part)!r}); import torch, torchvision; print(torch.__version__, torch.__file__); " \
               "sys.exit(0 if torch.cuda.is_available() and float((torch.ones(8, device='cuda') * 2).sum()) == 16 else 3)"
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        print(r.stdout.strip(), r.stderr.strip()[-500:], flush=True)
        ok = r.returncode == 0 or (keep and r.returncode == 3)
    if ok:
        shutil.rmtree(folder(), ignore_errors=True)
        (part / "ready").write_text("ok")
        os.replace(part, folder())
        print("The graphics card is ready.")
    else:
        shutil.rmtree(part, ignore_errors=True)
        (config.HOME / "gpu-failed").write_text("Delete this file to try again.")
        print("The graphics card can't be used, so the app uses the processor.")
    return ok
