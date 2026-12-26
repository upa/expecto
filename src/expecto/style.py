from __future__ import annotations

import asyncio
import contextlib
import os
import re
import unicodedata
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum

from expecto.fdio import write_all

_COLOR_NAMES = (
    "black", "red", "green", "yellow", "blue", "magenta", "cyan", "white",
)
_RGB = re.compile(r"#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})")


@dataclass(frozen=True)
class Colors:
    """The colors of what expecto writes, as SGR parameters, so that it is
    distinguishable at a glance from what the terminal produced
    (docs/Terminal.md §6)."""

    text: str = "90"  # bright-black, gray on most terminals
    query: str = "34"  # blue
    slash_command: str = "36"  # cyan
    code: str = "36"  # cyan
    action: str = "33"  # yellow
    notice: str = "32"  # green
    problem: str = "31"  # red


# Set once at startup from config.toml's [color].
_colors = Colors()


# Shown while waiting for an LLM or an MCP call.
SPINNER_FRAMES = "⠋⠙⠸⢰⣠⣄⡆⠇"
SPINNER_INTERVAL_S = 0.08


def parse_color(value: str) -> str:
    """Turn a color name or "#rrggbb" into the SGR parameters of that
    foreground color. A name follows the terminal's theme.

    Raises ValueError on anything else, so an unparseable value cannot
    reach the terminal as a broken escape sequence."""
    if value.startswith("#"):
        match = _RGB.fullmatch(value)
        if match is None:
            raise ValueError(f'expected "#rrggbb", got {value!r}')
        red, green, blue = (int(part, 16) for part in match.groups())
        return f"38;2;{red};{green};{blue}"
    name = value.removeprefix("bright-")
    if name not in _COLOR_NAMES:
        raise ValueError(
            f'expected "#rrggbb", {", ".join(_COLOR_NAMES)}, or one of these '
            f'names after "bright-", got {value!r}',
        )
    return str((30 if name == value else 90) + _COLOR_NAMES.index(name))


def set_colors(colors: Colors) -> None:
    global _colors
    _colors = colors


def sgr() -> str:
    """The escape sequence for expecto's text without a mark, the agent's
    answer, and the commands that the agent types."""
    return f"\x1b[{_colors.text}m"


def query_sgr() -> str:
    """The escape sequence for the query prompt and the text typed into it."""
    return f"\x1b[{_colors.query}m"


def slash_command_sgr() -> str:
    """The escape sequence for a command to expecto typed into the query line."""
    return f"\x1b[{_colors.slash_command}m"


def code_sgr() -> str:
    """The escape sequence for code in the agent's answer."""
    return f"\x1b[{_colors.code}m"


class Mark(StrEnum):
    """What a line of expecto's own begins with (docs/Terminal.md §6)."""

    ACTION = "▸"  # what the agent is about to do
    NOTICE = "●"  # a notice or a result
    PROBLEM = "!"  # a risk, a warning, or an error


def mark_sgr(mark: Mark) -> str:
    """The escape sequence for the mark."""
    params = {
        Mark.ACTION: _colors.action,
        Mark.NOTICE: _colors.notice,
        Mark.PROBLEM: _colors.problem,
    }[mark]
    return f"\x1b[{params}m"


def show(
    fd: int, mark: Mark, text: str, *, start: str = "\r\n", end: str = "",
) -> None:
    """Write text to the user's terminal, each line after the mark. The text
    has the color of the mark, except in a notice."""
    text_sgr = sgr() if mark is Mark.NOTICE else ""
    prefix = f"{mark_sgr(mark)}{mark} {text_sgr}"
    lines = "\r\n".join(prefix + line for line in text.splitlines())
    write_all(fd, f"{start}{lines}\x1b[0m{end}".encode())


def is_hidden(ch: str) -> bool:
    """Whether a character shows nothing or reorders the text around it."""
    return unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp")


def one_line(text: str, max_chars: int) -> str:
    """Text from an LLM or a backend, made safe to show in one line."""
    cleaned = "".join(" " if is_hidden(ch) else ch for ch in text)
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= max_chars else cleaned[:max_chars] + "..."


def terminal_columns(fd: int) -> int:
    try:
        cols = os.get_terminal_size(fd).columns
    except OSError:
        cols = 80
    return cols if cols > 0 else 80


def fresh_line(fd: int) -> str:
    """Move to the start of a line, unless the cursor is already there.

    A full row of spaces wraps to the next row, except from column 0."""
    return " " * terminal_columns(fd) + "\r"


def horizontal_rule(fd: int) -> str:
    return "─" * terminal_columns(fd)


@contextlib.asynccontextmanager
async def spinner(
    fd: int, overwritten: Callable[[], bool] = lambda: False,
) -> AsyncIterator[None]:
    """Show a spinner at the cursor during the block and erase it after,
    also on cancellation. Once overwritten() is true, other text has taken
    its place, and it is neither drawn nor erased any more."""
    def draw(index: int, control: str) -> None:
        char = SPINNER_FRAMES[index % len(SPINNER_FRAMES)]
        write_all(fd, f"{control}{sgr()}{char}\x1b[0m".encode())

    async def spin() -> None:
        index = 0
        while True:
            await asyncio.sleep(SPINNER_INTERVAL_S)
            if overwritten():
                return
            index += 1
            draw(index, "\x1b8")

    draw(0, "\x1b7")
    task = asyncio.get_running_loop().create_task(spin())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if not overwritten():
            write_all(fd, b"\x1b8\x1b[J")
