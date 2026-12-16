"""Tools the model can call. Schemas are constant so the request prefix stays cacheable."""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from . import safety, sysinfo

if TYPE_CHECKING:
    from .config import Config
    from .ui import UI

TOOLS: list[dict] = [
    {"type": "function", "function": {
        "name": "get_system_info",
        "description": "Distro, kernel, init, package manager, uptime, load, memory, disk, CPU, desktop.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "list_directory",
        "description": "List files in a directory (default: the working directory) with sizes. "
                       "Noisy folders like .git and node_modules are not expanded.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Directory, relative to the working directory or absolute"},
            "depth": {"type": "integer", "description": "1 to 3 levels (default 1)"},
        }},
    }},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a text file: source, config or log. Small files come whole; for long files "
                       "you get the start (logs: the end) and can ask for a range with start_line. "
                       "The user is asked before it is shared. For the systemd journal use propose_command.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Relative to the working directory, absolute, or ~"},
            "start_line": {"type": "integer", "description": "First line to read, 1-based"},
            "lines": {"type": "integer", "description": "How many lines (default 200, max 1000)"},
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "search_packages",
        "description": "Search the system's package repositories by name or keyword.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "propose_command",
        "description": "Propose one shell command. The user sees it with your explanation and decides "
                       "whether to run it; you get the exit code and output if they share it.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
            "explanation": {"type": "string", "description": "One line: what it does and why"},
        }, "required": ["command", "explanation"]},
    }},
]

MAX_SEND_BYTES = 24_000
MAX_READ = 2_000_000
MAX_LIST = 300
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache",
             ".pytest_cache", ".tox", ".cache", "target", ".next", ".gradle", ".idea"}
LOG_PATH = re.compile(r"(^/var/log/|\.log(\.\d+)?(\.gz)?$|\.gz$)")


def _human(n: int) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return str(n)
_QUERY_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+:@/-]{0,63}$")


def _clip(text: str, max_lines: int) -> tuple[str, bool]:
    lines = text.splitlines()
    clipped = len(lines) > max_lines
    text = "\n".join(lines[-max_lines:])
    if len(text) > MAX_SEND_BYTES:
        text, clipped = text[-MAX_SEND_BYTES:], True
    return text, clipped


class Executor:
    def __init__(self, ui: "UI", cfg: "Config", cwd: Path | None = None, dest: str = "the model"):
        self.ui = ui
        self.dest = dest  # provider name, shown in share prompts
        self.cfg = cfg
        self.cwd = (cwd or Path.cwd()).resolve()
        self.allow_root: Path | None = None  # set when the user answers "a" (all files here)
        self.auto = cfg.auto  # run ordinary commands without asking

    def run(self, name: str, raw_args: str) -> str:
        try:
            args = json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return "Error: arguments were not valid JSON."
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            return f"Error: unknown tool {name}."
        try:
            return fn(**args)
        except TypeError as e:
            return f"Error: bad arguments ({e})."

    # -- tools ---------------------------------------------------------------

    def t_get_system_info(self) -> str:
        self.ui.note("checking system info")
        return sysinfo.live_details()

    def _resolve(self, path: str) -> Path:
        p = Path(os.path.expanduser(str(path or ".")))
        if not p.is_absolute():
            p = self.cwd / p
        try:
            return p.resolve()
        except OSError:
            return p

    def t_list_directory(self, path: str = ".", depth: int | None = None) -> str:
        root = self._resolve(path)
        if not root.is_dir():
            return f"Error: {root} is not a directory."
        depth = max(1, min(int(depth or 1), 3))
        self.ui.note(f"listing {self._short(root)}")
        lines: list[str] = []
        total = 0

        def walk(d: Path, level: int) -> None:
            nonlocal total
            try:
                entries = sorted(os.scandir(d), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            except OSError as e:
                lines.append("  " * level + f"(cannot read: {e.strerror})")
                return
            for e in entries:
                total += 1
                if len(lines) >= MAX_LIST:
                    continue
                pad = "  " * level
                if e.is_symlink():
                    try:
                        target = os.readlink(e.path)
                    except OSError:
                        target = "?"
                    lines.append(f"{pad}{e.name} -> {target}")
                elif e.is_dir():
                    if e.name in SKIP_DIRS:
                        lines.append(f"{pad}{e.name}/  (not expanded)")
                    else:
                        lines.append(f"{pad}{e.name}/")
                        if level + 1 < depth:
                            walk(Path(e.path), level + 1)
                else:
                    try:
                        size = _human(e.stat(follow_symlinks=False).st_size)
                    except OSError:
                        size = "?"
                    lines.append(f"{pad}{e.name}  {size}")

        walk(root, 0)
        if total > len(lines):
            lines.append(f"... {total - len(lines)} more entries not shown")
        return safety.as_data(str(root), "\n".join(lines) or "(empty)")

    def t_read_file(self, path: str, start_line: int | None = None, lines: int | None = None) -> str:
        p = self._resolve(path)
        shown = str(p)
        if safety.blocked_path(shown):
            self.ui.note(f"refused to read {shown} (private keys and passwords stay local)")
            return f"Refused: {shown} holds secrets and is never shared."
        count = max(1, min(int(lines or self.cfg.max_file_lines), 1000))
        is_log = bool(LOG_PATH.search(shown)) and not start_line
        try:
            if p.is_dir():
                return f"Error: {shown} is a directory. Use list_directory."
            raw = self._tail(p, count) if is_log else self._head(p)
        except PermissionError:
            return f"Error: permission denied for {shown}. You could propose a sudo command to read it."
        except FileNotFoundError:
            return f"Error: {shown} does not exist."
        except (OSError, EOFError) as e:
            return f"Error: could not read {shown} ({e.__class__.__name__})."
        if raw is None:
            return f"Error: {shown} looks binary."

        if is_log:
            text, clipped = _clip(raw, count)
            n_lines = len(text.splitlines())
            where = f"last {n_lines} lines" if clipped else f"{n_lines} lines"
        else:
            all_lines = raw.splitlines()
            total = len(all_lines)
            first = max(1, int(start_line or 1))
            if first > total:
                return f"Error: {shown} has only {total} lines."
            chunk = all_lines[first - 1:first - 1 + count]
            last = first + len(chunk) - 1
            text = "\n".join(f"{i:>5}  {l}" for i, l in enumerate(chunk, first))
            if len(text) > MAX_SEND_BYTES:
                text = text[:MAX_SEND_BYTES] + "\n... (cut: too long)"
            where = f"{total} lines" if (first, last) == (1, total) else f"lines {first}-{last} of {total}"

        if safety.is_env_file(p.name):
            text, n = safety.redact_env(text)
        else:
            text, n = safety.redact(text)
        detail = where + (f", {n} secret{'s' if n > 1 else ''} redacted" if n else "")

        if self.cfg.confirm_send:
            if self.allow_root and p.is_relative_to(self.allow_root):
                self.ui.note(f"sharing {self._short(p)} ({detail})")
            else:
                folder = self._folder_option(p)
                choice = self.ui.ask_share(f"Share {self._short(p)} ({detail}) with {self.dest}?",
                                           folder=self._short(folder) if folder else None)
                if choice == "all" and folder:
                    self.allow_root = folder
                elif choice != "yes":
                    return "The user declined to share this file."
        return f"{shown} ({where})\n" + safety.as_data(shown, text)

    def _folder_option(self, p: Path) -> Path | None:
        """Offer "all files here" only for the working directory, and never for ~ or /."""
        if self.cwd in (Path.home(), Path("/")) or not p.is_relative_to(self.cwd):
            return None
        return self.cwd

    def _short(self, p: Path) -> str:
        if p == self.cwd:
            return "."
        if p.is_relative_to(self.cwd) and self.cwd != Path("/"):
            return "./" + str(p.relative_to(self.cwd))
        home = Path.home()
        return "~/" + str(p.relative_to(home)) if p.is_relative_to(home) else str(p)

    @staticmethod
    def _head(p: Path) -> str | None:
        opener = gzip.open if p.suffix == ".gz" else open
        with opener(p, "rb") as f:
            raw = f.read(MAX_READ)
        if b"\x00" in raw[:8192]:
            return None
        return raw.decode("utf-8", errors="replace")

    @staticmethod
    def _tail(p: Path, max_lines: int) -> str | None:
        if p.suffix == ".gz":
            with gzip.open(p, "rb") as f:
                raw = f.read(4_000_000)
        else:
            with open(p, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                chunk = min(size, max(256_000, max_lines * 400))
                f.seek(size - chunk)
                raw = f.read(chunk)
        if b"\x00" in raw[:8192]:
            return None
        return raw.decode("utf-8", errors="replace")

    def t_search_packages(self, query: str) -> str:
        query = str(query).strip()
        if not _QUERY_OK.match(query):
            return "Error: use a plain package name or keyword."
        info = sysinfo.get()
        cmd = {
            "pacman": ["pacman", "-Ss", query],
            "apt": ["apt-cache", "search", query],
            "xbps": ["xbps-query", "-Rs", query],
            "emerge": ["eix", "-c", query] if shutil.which("eix") else ["emerge", "--search", query],
        }.get(info.pkg_manager)
        if not cmd or not shutil.which(cmd[0]):
            return f"Error: no supported package search for {info.pkg_manager}."
        self.ui.note(f"searching packages: {query}")
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                                 stdin=subprocess.DEVNULL).stdout
        except subprocess.TimeoutExpired:
            return "Error: package search timed out."
        out = out.strip() or "No packages found."
        lines = out.splitlines()
        if len(lines) > 80:
            out = "\n".join(lines[:80]) + f"\n... {len(lines) - 80} more lines"
        return safety.as_data(" ".join(cmd), out)

    def t_propose_command(self, command: str, explanation: str = "") -> str:
        command = str(command).strip()
        if not command:
            return "Error: empty command."
        risk = safety.classify(command)
        explanation = str(explanation).strip()
        if safety.needs_prompt(risk, self.auto):
            answer = self.ui.confirm_command(command, explanation, risk, auto=self.auto)
            if not safety.confirmed(risk, answer):
                return "The user chose not to run this command."
        else:
            self.ui.show_auto_command(command, explanation)
        code, output, interrupted = self.ui.run_command(command)
        status = "interrupted by the user" if interrupted else f"exit code {code}"
        if not output.strip():
            return f"Command ran ({status}). No output."
        text, _ = _clip(output, 150)
        text, n = safety.redact(text)
        extra = f", {n} secret{'s' if n > 1 else ''} redacted" if n else ""
        if self.auto:
            self.ui.note(f"sharing output{extra}")
        elif not self.ui.ask_send(f"Share the output{extra} with {self.dest}?", default=True,
                                enabled=self.cfg.confirm_send):
            return f"Command ran ({status}). The user did not share the output."
        return f"Command ran ({status}).\n" + safety.as_data(command, text)
