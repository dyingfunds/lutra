"""Entry point. Only stdlib is imported up front so the first line prints fast."""

from __future__ import annotations

import argparse
import os
import random
import sys
import time

from . import __version__

MAX_PIPED = 200_000
SLASH = [("/help", "show this help"), ("/model", "show the provider and model (change with lutra --setup)"), ("/auto", "toggle auto mode (or /auto on, /auto off)"),
         ("/clear", "forget the conversation"), ("/exit", "quit (or Ctrl+D)")]
AUTO_ON = "Auto mode on. Ordinary commands run without asking; risky and network ones still ask."
AUTO_OFF = "Auto mode off. Every command asks first."
TIPS = [
    'lutra "why is my wifi down"     one question, then exit',
    'dmesg | lutra "what\'s wrong"    ask about piped output',
    "Ctrl+C stops a reply · --debug shows timings",
]


def _args(argv):
    p = argparse.ArgumentParser(prog="lutra", description="A small terminal assistant for Linux.")
    p.add_argument("question", nargs="*", help="ask one question and exit")
    p.add_argument("--debug", action="store_true", help="print time to first token and total time")
    p.add_argument("--auto", action=argparse.BooleanOptionalAction, default=None,
                   help="auto mode (default): ordinary commands run without asking; risky and "
                        "network ones still ask. --no-auto asks for every command")
    p.add_argument("--setup", action="store_true", help="choose provider, API key, model and preferences")
    p.add_argument("--refresh", action="store_true", help="re-detect distro info instead of using the cache")
    p.add_argument("--version", action="version", version=f"lutra {__version__}")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    t0 = time.perf_counter()
    try:
        code = _main(argv, t0)
    except KeyboardInterrupt:
        sys.stderr.write("\n")
        code = 130
    sys.exit(code)


def _main(argv, t0: float) -> int:
    args = _args(argv)
    from . import config, theme
    from .ui import UI

    cfg = config.load()
    if args.auto is not None:
        cfg.auto = args.auto
    elif cfg.auto and not _has_tty():
        cfg.auto = False  # nobody watching (script, cron): don't run things unattended unless asked
    th = theme.load()
    ui = UI(th, debug=args.debug or cfg.debug)

    from . import providers, setup

    if args.setup or setup.needed(cfg):
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            ui.error("Lutra isn't set up yet. Run lutra --setup in a terminal, "
                     "or set LUTRA_API_KEY.")
            return 2
        saved = setup.run(ui, cfg)
        if saved is None:
            return 130
        if args.setup:
            return 0
        cfg = saved  # first run: carry straight on into the chat or question
        t0 = time.perf_counter()
        if args.auto is not None:
            cfg.auto = args.auto

    provider = providers.get(cfg.provider, cfg.base_url)
    key = config.api_key(provider)

    question = " ".join(args.question).strip()
    piped = None
    if not sys.stdin.isatty():
        piped = sys.stdin.read(MAX_PIPED + 1)
    interactive = not question and piped is None

    from .chat import Chat, ClientLoader

    client = ClientLoader(key, provider.base_url, prewarm=interactive)  # imports openai in the background

    if interactive:
        ui.greet(random.choice(th.greetings))
        ui.debug_line(f"startup {(time.perf_counter() - t0) * 1000:.0f} ms")

    from . import sysinfo

    chat = Chat(ui, cfg, sysinfo.get(refresh=args.refresh), th, client, provider)
    if interactive:
        return _repl(ui, chat, th)
    return _one_shot(ui, chat, cfg, question, piped)


def _one_shot(ui, chat, cfg, question: str, piped: str | None) -> int:
    from .safety import as_data, redact

    text = question
    if piped is not None:
        if not piped.strip():
            if not question:
                ui.error("Nothing came through the pipe. Add a question, like: lutra \"what's wrong\"")
                return 2
        else:
            clipped = len(piped) > MAX_PIPED
            data, n = redact(piped[-MAX_PIPED:])
            lines = len(data.splitlines())
            detail = f"{'last ' if clipped else ''}{lines} lines" + (f", {n} secrets redacted" if n else "")
            if _has_tty():
                ok = ui.ask_send(f"Share piped input ({detail}) with {chat.provider.name}?", default=True,
                                 enabled=cfg.confirm_send)
            else:
                ok = True  # no terminal to ask on: piping it in was the request
            if ok:
                text = (question or "Take a look at this.") + "\n\n" + as_data("stdin", data)
            elif not question:
                return 1
    return 0 if chat.ask(text) else 1


def _has_tty() -> bool:
    try:
        with open("/dev/tty"):
            return True
    except OSError:
        return False


def _repl(ui, chat, th) -> int:
    os.environ.setdefault("PROMPT_TOOLKIT_NO_CPR", "1")  # no completion menus, so no need for CPR
    from prompt_toolkit import PromptSession
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.history import FileHistory

    from .config import state_dir

    history = None
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        path = state_dir() / "history"
        path.touch(mode=0o600, exist_ok=True)
        history = FileHistory(str(path))
    except OSError:
        pass
    session = PromptSession(history=history)
    def prompt():
        mark = "auto › " if chat.tools.auto else "› "
        return FormattedText([(f"fg:{th.color} bold", mark)]) if ui.color else mark


    while True:
        try:
            line = session.prompt(prompt).strip()
        except KeyboardInterrupt:
            continue
        except EOFError:
            ui.say(th.bye)
            return 0
        if not line:
            continue
        if line.startswith("/") or line in ("exit", "quit"):
            cmd = line.split()[0].lower()
            if cmd in ("/exit", "/quit", "/q", "exit", "quit"):
                ui.say(th.bye)
                return 0
            if cmd == "/auto":
                arg = line.split()[1].lower() if len(line.split()) > 1 else ""
                chat.tools.auto = {"on": True, "off": False}.get(arg, not chat.tools.auto)
                ui.say(AUTO_ON if chat.tools.auto else AUTO_OFF)
            elif cmd == "/clear":
                chat.clear()
                ui.say(th.cleared)
            elif cmd == "/model":
                ui.say(f"{chat.provider.name}, {chat.model}. Run lutra --setup to change.")
            elif cmd in ("/help", "/?"):
                ui.help(SLASH, TIPS)
            else:
                ui.say(f"I don't know {cmd}. Try /help.")
            continue
        chat.ask(line)
