"""Loads theme.toml. Identity lives there, not in code."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class Theme:
    name: str = "Lutra"
    face: str = ":3"
    color: str = "#2bb3a3"
    greetings: tuple[str, ...] = ("Hi, I'm Lutra.",)
    bye: str = "Bye."
    cleared: str = "Fresh start."
    stopped: str = "Stopped."
    personality: str = ""
    rgb: tuple[int, int, int] = field(default=(43, 179, 163))


@lru_cache(maxsize=1)
def load(path: Path | None = None) -> Theme:
    path = path or Path(__file__).with_name("theme.toml")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return Theme()
    color = str(data.get("color", Theme.color))
    if not _HEX.match(color):
        color = Theme.color
    rgb = tuple(int(color[i : i + 2], 16) for i in (1, 3, 5))
    greetings = tuple(str(g) for g in data.get("greetings", ()) if str(g).strip()) or Theme.greetings
    return Theme(
        name=str(data.get("name", Theme.name)),
        face=str(data.get("face", Theme.face)),
        color=color,
        greetings=greetings,
        bye=str(data.get("bye", Theme.bye)),
        cleared=str(data.get("cleared", Theme.cleared)),
        stopped=str(data.get("stopped", Theme.stopped)),
        personality=str(data.get("personality", "")).strip(),
        rgb=rgb,  # type: ignore[arg-type]
    )
