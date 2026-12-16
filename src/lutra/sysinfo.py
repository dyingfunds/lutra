"""Distro, package manager and init system detection, cached on disk."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from .config import cache_dir

CACHE_VERSION = 2
CACHE_TTL = 7 * 24 * 3600
OS_RELEASE = Path("/etc/os-release")

FAMILY_PM = {
    "gentoo": "emerge",
    "void": "xbps",
    "arch": "pacman",
    "debian": "apt",
}


@dataclass
class SysInfo:
    name: str
    id: str
    family: str          # gentoo | void | arch | debian | unknown
    version: str
    pkg_manager: str     # emerge | xbps | pacman | apt | unknown
    aur_helper: str      # paru/yay on arch, else ""
    init: str            # systemd | openrc | runit | s6 | dinit | ...
    kernel: str

    def summary(self) -> str:
        pm = self.pkg_manager
        if self.aur_helper:
            pm += f" (AUR helper: {self.aur_helper})"
        fam = f" ({self.family} family)" if self.family not in ("unknown", self.id) else ""
        ver = f" {self.version}" if self.version else ""
        return f"{self.name}{ver}{fam}; package manager: {pm}; init: {self.init}; kernel {self.kernel}"


def parse_os_release(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        try:
            parts = shlex.split(val)
            val = parts[0] if parts else ""
        except ValueError:
            val = val.strip("\"'")
        out[key.strip()] = val
    return out


def detect_family(osr: dict[str, str]) -> str:
    ids = [osr.get("ID", "").lower()] + osr.get("ID_LIKE", "").lower().split()
    # Order matters: Ubuntu/Mint list "debian" in ID_LIKE, Manjaro/EndeavourOS list "arch".
    for ident in ids:
        if ident in ("gentoo", "funtoo"):
            return "gentoo"
        if ident == "void":
            return "void"
        if ident in ("arch", "archlinux"):
            return "arch"
        if ident in ("debian", "ubuntu", "linuxmint", "mint", "raspbian"):
            return "debian"
    return "unknown"


def detect_pkg_manager(family: str, which: Callable[[str], str | None] = shutil.which) -> str:
    if family in FAMILY_PM:
        return FAMILY_PM[family]
    for binary, name in (("pacman", "pacman"), ("apt-get", "apt"), ("xbps-install", "xbps"),
                         ("emerge", "emerge"), ("dnf", "dnf"), ("zypper", "zypper")):
        if which(binary):
            return name
    return "unknown"


def detect_init(pid1_comm: str, exists: Callable[[str], bool] = os.path.exists) -> str:
    comm = pid1_comm.strip()
    if exists("/run/systemd/system") or comm == "systemd":
        return "systemd"
    if comm in ("runit", "runit-init") or exists("/run/runit"):
        return "runit"
    if comm == "openrc-init" or exists("/run/openrc"):
        return "openrc"
    if comm.startswith("s6") or exists("/run/s6"):
        return "s6"
    if comm == "dinit":
        return "dinit"
    return comm or "unknown"


def _read(path: str | Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def detect() -> SysInfo:
    osr = parse_os_release(_read(OS_RELEASE) or _read("/usr/lib/os-release"))
    family = detect_family(osr)
    aur = ""
    if family == "arch":
        aur = next((h for h in ("paru", "yay") if shutil.which(h)), "")
    return SysInfo(
        name=osr.get("PRETTY_NAME") or osr.get("NAME") or "Linux",
        id=osr.get("ID", "linux"),
        family=family,
        version=osr.get("VERSION_ID", ""),
        pkg_manager=detect_pkg_manager(family),
        aur_helper=aur,
        init=detect_init(_read("/proc/1/comm")),
        kernel=os.uname().release,
    )


def get(refresh: bool = False, cache_path: Path | None = None) -> SysInfo:
    """Cached detection. Re-detects if os-release or the kernel changed, or after a week."""
    cache_path = cache_path or cache_dir() / "sysinfo.json"
    try:
        stamp = OS_RELEASE.stat().st_mtime
    except OSError:
        stamp = 0.0
    kernel = os.uname().release
    if not refresh:
        try:
            data = json.loads(cache_path.read_text())
            if (data.get("v") == CACHE_VERSION and data.get("stamp") == stamp
                    and time.time() - data.get("at", 0) < CACHE_TTL
                    and data["info"].get("kernel") == kernel):
                return SysInfo(**data["info"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    info = detect()
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps({"v": CACHE_VERSION, "stamp": stamp,
                                          "at": time.time(), "info": asdict(info)}))
    except OSError:
        pass
    return info


def live_details() -> str:
    """Fresh, cheap details for the get_system_info tool."""
    lines = [get().summary()]
    up = _read("/proc/uptime").split()
    if up:
        secs = int(float(up[0]))
        lines.append(f"uptime: {secs // 86400}d {secs % 86400 // 3600}h {secs % 3600 // 60}m")
    load = _read("/proc/loadavg").split()
    if load:
        lines.append(f"load: {' '.join(load[:3])} (cpus: {os.cpu_count()})")
    mem = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            mem[k] = int(v.split()[0]) // 1024
    if mem:
        lines.append(f"memory: {mem.get('MemAvailable', 0)} MiB free of {mem.get('MemTotal', 0)} MiB; "
                     f"swap {mem.get('SwapFree', 0)} MiB free of {mem.get('SwapTotal', 0)} MiB")
    for mount in ("/", "/home"):
        try:
            st = os.statvfs(mount)
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize / 2**30
        free = st.f_bavail * st.f_frsize / 2**30
        lines.append(f"disk {mount}: {free:.1f} GiB free of {total:.1f} GiB")
    cpu = next((l.split(":", 1)[1].strip() for l in _read("/proc/cpuinfo").splitlines()
                if l.startswith("model name")), "")
    if cpu:
        lines.append(f"cpu: {cpu}")
    for var, label in (("XDG_CURRENT_DESKTOP", "desktop"), ("XDG_SESSION_TYPE", "session"),
                       ("SHELL", "shell")):
        if os.environ.get(var):
            lines.append(f"{label}: {os.environ[var]}")
    return "\n".join(lines)
