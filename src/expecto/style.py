from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator, Callable

from expecto.fdio import write_all

# The color in which expecto writes for itself — the query prompt,
# [expecto: ...] messages, the echoed command, and the LLM's answer —
# so it is distinguishable at a glance from what the terminal produced
# (docs/Terminal.md §6). Set once at startup from config.toml's `color`.
# The default is an SGR parameter rather than an RGB value, so that it
# follows the terminal's theme.
DEFAULT_COLOR = "90"  # bright black: gray on most terminals
DEFAULT_SLASH_COMMAND_COLOR = "36"  # cyan

_RGB = re.compile(r"#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})")
_sgr: str = f"\x1b[{DEFAULT_COLOR}m"
# The query prompt and the text typed into it may have a color of their
# own (config.toml's `query_color`); None means "same as _sgr".
_query_sgr: str | None = None
_slash_command_sgr: str = f"\x1b[{DEFAULT_SLASH_COMMAND_COLOR}m"


# Shown while waiting for an LLM or an MCP call.
SPINNER_FRAMES = "⠋⠙⠸⢰⣠⣄⡆⠇"
SPINNER_INTERVAL_S = 0.08


def parse_color(value: str) -> str:
    """Turn "#rrggbb" into the SGR parameters of that foreground color.

    Raises ValueError on anything else, so an unparseable value cannot
    reach the terminal as a broken escape sequence."""
    match = _RGB.fullmatch(value)
    if match is None:
        raise ValueError(f'expected "#rrggbb", got {value!r}')
    red, green, blue = (int(part, 16) for part in match.groups())
    return f"38;2;{red};{green};{blue}"


def set_color(params: str) -> None:
    """Set expecto's color, as SGR parameters (see parse_color)."""
    global _sgr
    _sgr = f"\x1b[{params}m"


def set_query_color(params: str | None) -> None:
    """Set the query prompt's color; None makes it follow set_color()."""
    global _query_sgr
    _query_sgr = None if params is None else f"\x1b[{params}m"


def set_slash_command_color(params: str) -> None:
    """Set the color of a command to expecto typed into the query line."""
    global _slash_command_sgr
    _slash_command_sgr = f"\x1b[{params}m"


def sgr() -> str:
    """The escape sequence that switches the outer tty to expecto's color."""
    return _sgr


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


def query_sgr() -> str:
    """The escape sequence for the query prompt and the text typed into it."""
    return _query_sgr if _query_sgr is not None else _sgr


def slash_command_sgr() -> str:
    """The escape sequence for a command to expecto typed into the query line."""
    return _slash_command_sgr
