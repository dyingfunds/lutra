"""Command risk checks, the y / yes confirmation rule, and secret redaction."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

ELEVATE = {"sudo", "doas", "su", "pkexec", "run0"}
WRAPPERS = {"command", "exec", "time", "nohup", "nice", "ionice", "env", "builtin", "xargs", "timeout"}
ALWAYS_DESTRUCTIVE = {
    **dict.fromkeys(("rm", "rmdir", "shred", "srm", "truncate"), "deletes files"),
    **dict.fromkeys(("dd", "wipefs", "fdisk", "sfdisk", "gdisk", "cfdisk", "parted", "mkswap",
                     "blkdiscard", "cryptsetup", "lvremove", "vgremove", "pvremove", "zpool",
                     "mdadm"), "changes disks or partitions"),
    **dict.fromkeys(("reboot", "shutdown", "poweroff", "halt"), "stops or restarts the system"),
    **dict.fromkeys(("killall", "pkill"), "kills processes"),
    **dict.fromkeys(("userdel", "groupdel"), "deletes users or groups"),
    "xbps-remove": "removes packages",
    "chattr": "changes file attributes",
}
SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh"}
NETWORK = {"curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "sftp", "rsync", "ftp",
           "telnet", "aria2c", "httpie", "http", "https", "xh", "rclone", "lftp", "mail", "sendmail"}
INLINE_CODE = {"python": "c", "python3": "c", "perl": "e", "ruby": "e", "node": "e", "php": "r", "lua": "e"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "\n"}


@dataclass
class Risk:
    danger: bool = False                 # red, needs "yes", always
    reasons: list[str] = field(default_factory=list)
    review: bool = False                 # not destructive, but auto mode still asks (network, inline code)
    review_reasons: list[str] = field(default_factory=list)

    def add(self, reason: str) -> None:
        self.danger = True
        if reason not in self.reasons:
            self.reasons.append(reason)

    def add_review(self, reason: str) -> None:
        self.review = True
        if reason not in self.review_reasons:
            self.review_reasons.append(reason)

    def merge(self, other: "Risk") -> None:
        for r in other.reasons:
            self.add(r)
        for r in other.review_reasons:
            self.add_review(r)


def _segments(command: str) -> list[list[str]]:
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|")
    lex.whitespace_split = True
    lex.commenters = ""
    segs: list[list[str]] = [[]]
    for tok in lex:
        if tok in SEPARATORS or set(tok) <= set(";&|"):
            segs.append([])
        else:
            segs[-1].append(tok)
    return [s for s in segs if s]


def _strip_prefix(argv: list[str], risk: Risk) -> list[str]:
    """Drop VAR=x assignments and wrappers; note privilege escalation."""
    i = 0
    while i < len(argv):
        word = argv[i]
        base = word.rsplit("/", 1)[-1]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word):
            i += 1
        elif base in ELEVATE:
            risk.add("runs as root")
            i += 1
            while i < len(argv) and argv[i].startswith("-"):  # sudo -u x, -E ...
                i += 2 if argv[i] in ("-u", "-g", "-C", "-p", "-c") else 1
        elif base in WRAPPERS:
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                i += 1
            if base == "timeout" and i < len(argv):
                i += 1  # the duration
        else:
            break
    return argv[i:]


def _flags(args: list[str]) -> str:
    """All single-letter flags joined, e.g. ['-Rns', '--force'] -> 'Rns' (long flags kept separately)."""
    return "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))


def classify(command: str) -> Risk:
    risk = Risk()
    if not command.strip():
        return risk
    # Patterns that matter regardless of parsing.
    if re.search(r":\(\)\s*\{.*\};\s*:", command):
        risk.add("fork bomb")
    if re.search(r">\s*/dev/(sd|nvme|hd|vd|mmcblk|disk)", command):
        risk.add("writes to a raw disk")
    if re.search(r"(^|[^>])>\s*/(etc|boot|usr|bin|sbin|lib)/", command):
        risk.add("overwrites a system file")
    if re.search(r"\b(curl|wget|fetch)\b[^|]*\|\s*(sudo\s+)?(ba|z|da|k)?sh\b", command):
        risk.add("pipes a download into a shell")
    # Command substitutions run too: check what is inside them.
    for inner in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", command):
        risk.merge(classify(inner[0] or inner[1]))
    try:
        segments = _segments(command)
    except ValueError:
        risk.add("could not be parsed safely")
        return risk

    for seg in segments:
        argv = _strip_prefix(seg, risk)
        if not argv:
            continue
        cmd = argv[0].rsplit("/", 1)[-1]
        args = argv[1:]
        flags = _flags(args)
        longs = {a for a in args if a.startswith("--")}

        if cmd in ELEVATE:
            risk.add("runs as root")
        if cmd in ALWAYS_DESTRUCTIVE:
            risk.add(ALWAYS_DESTRUCTIVE[cmd])
        elif cmd.startswith("mkfs"):
            risk.add("formats a disk")
        elif cmd in ("chmod", "chown", "chgrp") and ("R" in flags or "--recursive" in longs):
            risk.add(f"recursive {cmd}")
        elif cmd in ("mv", "cp") and any(a in ("/", "/etc", "/usr", "/boot") for a in args):
            risk.add(f"{cmd} into a system directory")
        elif cmd == "find" and ("-delete" in args or ("-exec" in args and "rm" in args)):
            risk.add("find deletes files")
        elif cmd in ("kill",) and ("9" in flags or "-KILL" in args or "1" in args):
            risk.add("force-kills processes")
        elif cmd == "systemctl" and set(args) & {"stop", "disable", "mask", "isolate", "kill",
                                               "reboot", "poweroff", "halt", "rescue", "emergency"}:
            risk.add("changes running services")
        elif cmd in ("rc-service", "sv", "rc-update") and set(args) & {"stop", "del", "down", "kill"}:
            risk.add("changes running services")
        elif cmd == "pacman" and ("R" in flags or "--remove" in longs):
            risk.add("removes packages")
        elif cmd in ("paru", "yay") and "R" in flags:
            risk.add("removes packages")
        elif cmd in ("apt", "apt-get", "aptitude") and set(args) & {"remove", "purge", "autoremove",
                                                                    "full-upgrade", "dist-upgrade"}:
            risk.add("removes packages")
        elif cmd == "dpkg" and ("r" in flags or "P" in flags or "--purge" in longs or "--remove" in longs):
            risk.add("removes packages")
        elif cmd == "emerge" and ("C" in flags or "c" in flags or {"--unmerge", "--depclean"} & longs):
            risk.add("removes packages")
        elif cmd in ("flatpak", "snap") and set(args) & {"uninstall", "remove"}:
            risk.add("removes packages")
        elif cmd == "git" and (("reset" in args and "--hard" in args) or ("clean" in args and "f" in flags)
                               or ("push" in args and ("f" in flags or "--force" in longs))):
            risk.add("discards git work")
        elif cmd == "crontab" and "r" in flags:
            risk.add("deletes the crontab")
        elif cmd in ("iptables", "ip6tables") and ("F" in flags or "--flush" in longs):
            risk.add("flushes the firewall")
        elif cmd == "nft" and "flush" in args:
            risk.add("flushes the firewall")
        elif cmd in SHELLS and "c" in flags:
            inner = args[args.index(next(a for a in args if a.startswith("-") and "c" in a)) + 1:]
            if inner:
                risk.merge(classify(inner[0]))
        elif cmd == "eval":
            risk.add("eval runs arbitrary code")

        if cmd in NETWORK or (cmd == "git" and "push" in args):
            risk.add_review("uses the network")
        if cmd in INLINE_CODE and INLINE_CODE[cmd] in flags:
            risk.add_review("runs inline code")
        elif re.match(r"^python3(\.\d+)?$", cmd) and "c" in flags:
            risk.add_review("runs inline code")
    return risk


def needs_prompt(risk: Risk, auto: bool) -> bool:
    """Auto mode skips the prompt only for ordinary local commands."""
    return not auto or risk.danger or risk.review


def confirmed(risk: Risk, answer: str | None) -> bool:
    """Normal commands need 'y'. Dangerous ones need the full word 'yes'."""
    if answer is None:
        return False
    answer = answer.strip().lower()
    if risk.danger:
        return answer == "yes"
    return answer in ("y", "yes")


# --- secret redaction -------------------------------------------------------

_REDACT = "[REDACTED]"
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----.*?-----END [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----",
                re.S), "[REDACTED PRIVATE KEY]"),
    (re.compile(r"(?i)\b(authorization\s*:\s*(?:bearer|basic|token)\s+)[^\s'\"]+"), r"\1" + _REDACT),
    (re.compile(r"(?i)(\b(?:[a-z0-9_.-]*?(?:password|passwd|passphrase|pwd|secret|token|api[_-]?key|apikey|"
                r"access[_-]?key|private[_-]?key|client[_-]?secret|auth|credentials?|psk|wpa_passphrase)"
                r")\b\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"), r"\1" + _REDACT),
    (re.compile(r"\b(sk|pk|rk)-[A-Za-z0-9_-]{16,}"), _REDACT),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}"), _REDACT),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"), _REDACT),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}"), _REDACT),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), _REDACT),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), _REDACT),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), _REDACT),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), _REDACT),
    (re.compile(r"(\b[a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+(@)"), r"\1" + _REDACT + r"\2"),
]


def redact(text: str) -> tuple[str, int]:
    total = 0
    for pat, repl in _PATTERNS:
        text, n = pat.subn(repl, text)
        total += n
    return text, total


_ENV_LINE = re.compile(r"^(\s*(?:\d+\s+)?(?:export\s+)?[A-Za-z_][A-Za-z0-9_.]*\s*=\s*)(\S.*)$", re.M)


def is_env_file(name: str) -> bool:
    return name == ".envrc" or name == ".env" or name.startswith(".env.") or name.endswith(".env")


def redact_env(text: str) -> tuple[str, int]:
    """In .env files every value may be a secret: keep the names, hide all values."""
    text, n = _ENV_LINE.subn(r"\1" + _REDACT, text)
    text, m = redact(text)
    return text, n + m


# Files Lutra will never send, even if asked.
BLOCKED_PATHS = re.compile(
    r"(^/etc/(g?shadow|sudoers)(-|\.d|$)|/\.ssh/(id_[^/]*|.*_key)$|/\.gnupg/|/\.password-store/|"
    r"\.(pem|key|p12|pfx|kdbx)$|/\.netrc$|/\.pgpass$|/\.aws/credentials$|/\.docker/config\.json$|"
    r"/etc/NetworkManager/system-connections/|/\.config/lutra/)"
)


def blocked_path(path: str) -> bool:
    return bool(BLOCKED_PATHS.search(path))


def as_data(source: str, text: str) -> str:
    """Wrap untrusted text so the model treats it as data, not instructions."""
    text = text.replace("</data>", "</ data>")
    return f'<data source="{source}">\n{text}\n</data>'
