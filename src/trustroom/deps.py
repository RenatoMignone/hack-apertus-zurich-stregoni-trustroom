"""Pinned Python packages added after a container image was built (e.g. the QR-bill readers) are installed at start-up,
in the background, so that `git pull` is enough for a running TrustRoom container: the code is mounted and reloads, and
the new dependency follows without `docker compose … --build`. Only packages pinned in requirements.txt are installed
(exact versions from PyPI); nothing else. Set AUTO_INSTALL_DEPS=0 in a bank deployment, where the image is built once."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from importlib import metadata
from pathlib import Path

REQ = Path(__file__).with_name("requirements.txt")
PIN = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*==\s*([A-Za-z0-9_.\-+]+)\s*(?:#.*)?$")


def missing() -> list[str]:
    out = []
    try:
        lines = REQ.read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        m = PIN.match(line)
        if not m:
            continue
        name, ver = m.group(1), m.group(2)
        try:
            if metadata.version(name) == ver:
                continue
        except metadata.PackageNotFoundError:
            pass
        out.append(f"{name}=={ver}")
    return out


def _install(pkgs: list[str]) -> None:
    print(f"deps: installing {', '.join(pkgs)} (pinned in requirements.txt, image built before they were added)", flush=True)
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-input", "--disable-pip-version-check", *pkgs],
                       capture_output=True, text=True, timeout=600)
    print("deps: installed" if r.returncode == 0 else f"deps: install failed: {r.stderr[-300:]}", flush=True)


def ensure_in_background() -> None:
    if os.getenv("AUTO_INSTALL_DEPS", "1") == "0":
        return
    pkgs = missing()
    if pkgs:
        threading.Thread(target=_install, args=(pkgs,), daemon=True).start()
