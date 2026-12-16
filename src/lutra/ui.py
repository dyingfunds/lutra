"""Terminal output: the :3, the waiting dots, streamed markdown, panels and prompts.

rich is imported lazily so the greeting appears before any heavy import.
No backgrounds are painted anywhere, so transparent/blurred terminals look right.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .safety import Risk
    from .theme import Theme

RED = "#e05561"
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U0000FE0F\U0000200D"
    "\U00002B50\U00002B55\U00002934\U00002935\U00003030\U0000303D\U00003297\U00003299]"
)


def strip_emoji(text: str) -> str:
    return _EMOJI.sub("", text)


def _fence_open(text: str) -> bool:
    return sum(1 for l in text.splitlines() if l.lstrip().startswith(("```", "~~~"))) % 2 == 1


class Spinner:
    """`:3` followed by cycling dots. Stops instantly; never holds output back."""

    def __init__(self, prefix: str):
        self.prefix = prefix
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        i = 0
        while not self._stop.is_set():
            with self._lock:
                if self._stop.is_set():
                    break
                sys.stdout.write(f"\r{self.prefix} {'.' * (i % 3 + 1):<3}")
                sys.stdout.flush()
            i += 1
            self._stop.wait(0.28)

    def stop(self) -> None:
        if not self._thread:
            return
        with self._lock:
            self._stop.set()
            sys.stdout.write("\r\x1b[2K")
            sys.stdout.flush()
        self._thread = None


class UI:
    def __init__(self, theme: "Theme", debug: bool = False):
        self.th = theme
        self.debug = debug
        self.tty = sys.stdout.isatty()
        self.color = self.tty and not os.environ.get("NO_COLOR")
        r, g, b = theme.rgb
        self._face = f"\x1b[38;2;{r};{g};{b}m{theme.face}\x1b[0m" if self.color else theme.face
        self._console = None
        self._spinner: Spinner | None = None
        self._live = None
        self._buf = ""
        self._first_row = True
        self._started = False
        self._last_paint = 0.0

    # -- basics ------------------------------------------------------------------

    @property
    def console(self):
        if self._console is None:
            from rich.console import Console
            from rich.theme import Theme as RichTheme

            c = self.th.color
            self._console = Console(
                highlight=False, emoji=False, markup=False,
                no_color=not self.color, force_terminal=self.tty or None,
                theme=RichTheme({
                    "markdown.code": f"bold {c}",
                    "markdown.code_block": "none",
                    "markdown.block_quote": "italic",
                    "markdown.list": c,
                    "markdown.item.number": c,
                    "markdown.h1": "bold",
                    "markdown.h2": f"bold {c}",
                    "markdown.h3": f"bold {c}",
                    "markdown.h4": "bold italic",
                    "markdown.link": c,
                    "markdown.table.border": "dim",
                    "markdown.table.header": f"bold {c}",
                }),
            )
        return self._console

    def _err(self, text: str) -> None:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()

    def greet(self, text: str) -> None:
        sys.stdout.write(f"{self._face} {text}\n")
        sys.stdout.flush()

    def say(self, text: str) -> None:
        """A short line from Lutra itself (not the model)."""
        if self.tty:
            sys.stdout.write(f"{self._face} {text}\n")
            sys.stdout.flush()
        else:
            self._err(text)

    def error(self, text: str) -> None:
        # Calm, plain, no jokes. Goes to stderr so piped output stays clean.
        face = self._face if sys.stderr.isatty() else self.th.face
        self._err(f"{face} {text}")

    def note(self, text: str) -> None:
        if sys.stderr.isatty() and self.color:
            self._err(f"\x1b[2m  · {text}\x1b[0m")
        else:
            self._err(f"  · {text}")

    def debug_line(self, text: str) -> None:
        if self.debug:
            self._err(f"\x1b[2m[debug] {text}\x1b[0m" if sys.stderr.isatty() else f"[debug] {text}")

    # -- streaming reply -----------------------------------------------------------

    def start_wait(self) -> None:
        self._buf, self._first_row, self._started = "", True, False
        if self.tty:
            self._spinner = Spinner(self._face)
            self._spinner.start()

    def _stop_spinner(self) -> None:
        if self._spinner:
            self._spinner.stop()
            self._spinner = None

    def _row(self, text: str, first: bool):
        from rich.markdown import Markdown
        from rich.table import Table
        from rich.text import Text

        grid = Table.grid(padding=(0, 1), expand=True)
        grid.add_column(no_wrap=True, width=len(self.th.face))
        grid.add_column(ratio=1)
        face = Text(self.th.face, style=self.th.color if self.color else "") if first else Text("")
        grid.add_row(face, _markdown(text))
        return grid

    def feed(self, text: str) -> None:
        text = strip_emoji(text)
        if not text:
            return
        if not self._started:
            self._started = True
            self._stop_spinner()
            if self.tty:
                from rich.live import Live

                self._live = Live(console=self.console, auto_refresh=False, transient=False,
                                  vertical_overflow="visible")
                self._live.start()
            else:
                text = text.lstrip()
        if not self.tty:
            sys.stdout.write(text)
            sys.stdout.flush()
            return
        self._buf += text
        self._commit_blocks()
        now = time.perf_counter()
        if now - self._last_paint > 0.04 or self._last_paint == 0.0:
            self._paint()
            self._last_paint = now

    def _paint(self) -> None:
        if self._live is not None:
            self._live.update(self._row(self._buf.lstrip("\n"), self._first_row), refresh=True)

    def _commit(self, done: str, gap: bool = True) -> None:
        """Print finished markdown permanently, so the live region stays small."""
        if not done.strip():
            return
        self._live.update(self._row(done.strip("\n"), self._first_row), refresh=True)
        self._live.stop()
        self._first_row = False
        from rich.live import Live

        if gap:
            self.console.print()
        self._live = Live(console=self.console, auto_refresh=False, transient=False,
                          vertical_overflow="visible")
        self._live.start()

    def _commit_blocks(self) -> None:
        # Commit up to the last blank line that is outside a code fence.
        cut = self._buf.rfind("\n\n")
        while cut > 0 and _fence_open(self._buf[:cut]):
            cut = self._buf.rfind("\n\n", 0, cut)
        if cut > 0:
            done, self._buf = self._buf[:cut], self._buf[cut + 2:]
            self._commit(done)
            return
        # A very long block (usually code) would outgrow the screen: split it.
        height = self.console.size.height
        lines = self._buf.split("\n")
        if len(lines) > max(8, min(24, height // 2)):
            keep = lines[-4:]
            done = "\n".join(lines[:-4])
            if _fence_open(done):
                header = next(l for l in reversed(done.splitlines()) if l.lstrip().startswith(("```", "~~~")))
                self._buf = header.strip() + "\n" + "\n".join(keep)
                done += "\n```"
                self._commit(done, gap=False)
            else:
                self._buf = "\n".join(keep)
                self._commit(done)

    def end_reply(self) -> None:
        self._stop_spinner()
        if self._live is not None:
            if self._buf.strip():
                self._live.update(self._row(self._buf.strip("\n"), self._first_row), refresh=True)
            self._live.stop()
            self._live = None
        elif self._started and not self.tty:
            sys.stdout.write("\n")
            sys.stdout.flush()
        self._buf, self._started, self._last_paint = "", False, 0.0

    def abort_reply(self) -> None:
        try:
            self.end_reply()
        except Exception:
            self._live = None

    # -- prompts ---------------------------------------------------------------------

    def read_line(self, prompt: str) -> str | None:
        """Read one line from the terminal, even when stdin is a pipe. None if impossible."""
        out = sys.stderr if not self.tty else sys.stdout
        try:
            if sys.stdin.isatty():
                out.write(prompt)
                out.flush()
                line = sys.stdin.readline()
                return line.rstrip("\n") if line else None
            with open("/dev/tty", "r+") as tty:
                tty.write(prompt)
                tty.flush()
                return tty.readline().rstrip("\n")
        except (OSError, EOFError):
            return None
        except KeyboardInterrupt:
            out.write("\n")
            return None

    def _ansi(self, text: str, color: str, bold: bool = False) -> str:
        if not self.color:
            return text
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        return f"\x1b[{'1;' if bold else ''}38;2;{r};{g};{b}m{text}\x1b[0m"

    def show_auto_command(self, command: str, explanation: str) -> None:
        """Auto mode: show what is about to run, without asking."""
        from rich import box
        from rich.panel import Panel
        from rich.text import Text

        body = Text(command, style="bold")
        if explanation:
            body.append("\n" + explanation.splitlines()[0], style="dim")
        con = self.console if self.tty else _stderr_console(self)
        con.print(Panel(body, title=Text("running (auto)", style=self.th.color), title_align="left",
                        border_style=self.th.color, box=box.ROUNDED, expand=False, padding=(0, 1)))

    def confirm_command(self, command: str, explanation: str, risk: "Risk", auto: bool = False) -> str | None:
        from rich import box
        from rich.panel import Panel
        from rich.text import Text

        color = RED if risk.danger else self.th.color
        body = Text(command, style=f"bold {RED}" if risk.danger else "bold")
        if explanation:
            body.append("\n" + explanation.splitlines()[0], style="" if risk.danger else "dim")
        if risk.danger:
            title = "careful: " + ", ".join(risk.reasons)
        elif auto and risk.review:
            title = "auto paused: " + ", ".join(risk.review_reasons)
        else:
            title = "proposed command"
        con = self.console if self.tty else _stderr_console(self)
        con.print(Panel(body, title=Text(title, style=f"bold {color}"), title_align="left",
                        border_style=color, box=box.ROUNDED, expand=False, padding=(0, 1)))
        if risk.danger:
            return self.read_line(self._ansi("Type yes to run it: ", RED, bold=True))
        return self.read_line(self._ansi("Run it? [y/N] ", self.th.color))

    def ask_send(self, question: str, default: bool, enabled: bool = True) -> bool:
        if not enabled:
            return True
        hint = "[Y/n]" if default else "[y/N]"
        ans = self.read_line(self._ansi(f"{question} {hint} ", self.th.color))
        if ans is None:  # Ctrl+C, EOF or no terminal: never share by accident
            return False
        ans = ans.strip().lower()
        if not ans:
            return default
        return ans in ("y", "yes")

    def ask_share(self, question: str, folder: str | None = None) -> str:
        """Returns "yes", "no", or "all" (share every file under `folder` this session)."""
        hint = f"[y/N/a = all files in {folder}]" if folder else "[y/N]"
        ans = self.read_line(self._ansi(f"{question} {hint} ", self.th.color))
        ans = (ans or "").strip().lower()
        if ans in ("y", "yes"):
            return "yes"
        if folder and ans in ("a", "all"):
            return "all"
        return "no"

    def run_command(self, command: str) -> tuple[int, str, bool]:
        """Run an approved command, showing output live and keeping a copy for the model."""
        shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
        sink = sys.stdout if self.tty else sys.stderr
        chunks: list[bytes] = []
        size = 0
        interrupted = False
        try:
            proc = subprocess.Popen([shell, "-c", command], stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT)
        except OSError as e:
            return 127, f"could not start: {e}", False
        try:
            assert proc.stdout is not None
            while True:
                data = os.read(proc.stdout.fileno(), 4096)
                if not data:
                    break
                sink.buffer.write(data)
                sink.flush()
                chunks.append(data)
                size += len(data)
                while size > 96_000 and len(chunks) > 1:
                    size -= len(chunks.pop(0))
            code = proc.wait()
        except KeyboardInterrupt:
            interrupted = True
            try:
                code = proc.wait(timeout=3)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                proc.kill()
                code = proc.wait()
        output = b"".join(chunks).decode("utf-8", errors="replace")
        if output and not output.endswith("\n"):
            sink.write("\n")
        self.note("interrupted" if interrupted else f"exit {code}")
        return code, output, interrupted

    def help(self, commands: list[tuple[str, str]], tips: list[str]) -> None:
        from rich import box
        from rich.panel import Panel
        from rich.table import Table
        from rich.text import Text

        t = Table.grid(padding=(0, 2))
        for name, desc in commands:
            t.add_row(Text(name, style=f"bold {self.th.color}"), Text(desc))
        for tip in tips:
            t.add_row(Text(""), Text(tip, style="dim"))
        self.console.print(Panel(t, box=box.ROUNDED, border_style=self.th.color, expand=False,
                                 title=Text(self.th.name, style=f"bold {self.th.color}"),
                                 title_align="left"))


def _stderr_console(ui: UI):
    from rich.console import Console

    return Console(file=sys.stderr, highlight=False, emoji=False, markup=False,
                   no_color=not sys.stderr.isatty())


def _markdown(text: str):
    from rich.markdown import CodeBlock, Markdown
    from rich.syntax import Syntax

    class PlainCodeBlock(CodeBlock):
        def __rich_console__(self, console, options):
            code = str(self.text).rstrip()
            yield Syntax(code, self.lexer_name, theme="ansi_dark", word_wrap=True,
                         padding=0, background_color="default")

    class Md(Markdown):
        elements = {**Markdown.elements, "fence": PlainCodeBlock, "code_block": PlainCodeBlock}

    return Md(text, code_theme="ansi_dark", inline_code_theme=None, hyperlinks=False)
