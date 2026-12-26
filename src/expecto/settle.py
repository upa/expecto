from __future__ import annotations

import asyncio
import contextlib
import enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from expecto.screen_buffer import ScreenBuffer

# Once the shell reads input again, only the rest of its prompt is still to
# come.
READY_SETTLE_MS = 100


class ShellState(enum.Enum):
    """What the shell last reported by turning bracketed paste on or off."""

    INIT = "no report since the last input"
    RUNNING = "running a command"
    READY = "reading input"


class SettleResult(enum.Enum):
    FINISHED = "the shell reads input again"
    SETTLED = "no more output; whether the command finished is unknown"
    UNFINISHED = "the command has not finished"


async def _is_silent(output_seen: asyncio.Event, duration_ms: int) -> bool:
    """Wait for the next output. True when none arrives in time."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(output_seen.wait(), duration_ms / 1000)
    # Output can still arrive between the timeout and this line.
    if not output_seen.is_set():
        return True
    output_seen.clear()
    return False


async def wait_settle(
    output_seen: asyncio.Event,
    settle_ms: int,
    settle_timeout_ms: int,
) -> SettleResult:
    """Wait until no output arrives for settle_ms, or until
    settle_timeout_ms have passed.

    output_seen is set by the relay pump on every chunk of pty output; the
    functions of this module own clearing it (single consumer)."""
    output_seen.clear()
    loop = asyncio.get_running_loop()
    start = loop.time()
    while not await _is_silent(output_seen, settle_ms):
        if loop.time() - start >= settle_timeout_ms / 1000:
            return SettleResult.UNFINISHED
    return SettleResult.SETTLED


async def wait_finish(
    output_seen: asyncio.Event,
    screen: ScreenBuffer,
    settle_ms: int,
    settle_timeout_ms: int,
    typed: bool,
) -> SettleResult:
    """Wait until the command on the terminal finishes or needs input
    (docs/Execution.md §4), or until settle_timeout_ms have passed.

    typed tells whether something was typed right before. Otherwise text
    left on the cursor's row is old, and says nothing until there is new
    output."""
    changed = typed or output_seen.is_set()
    output_seen.clear()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settle_timeout_ms / 1000
    while loop.time() < deadline:
        ready = screen.shell_state is ShellState.READY and not screen.full_screen
        duration_ms = min(READY_SETTLE_MS, settle_ms) if ready else settle_ms
        if not await _is_silent(output_seen, duration_ms):
            changed = True
            continue
        if ready:
            return SettleResult.FINISHED
        if not changed:
            continue
        if screen.full_screen:
            return SettleResult.SETTLED
        if screen.get_cursor_line():
            # A prompt or a question.
            if screen.shell_state is ShellState.RUNNING:
                return SettleResult.UNFINISHED
            return SettleResult.SETTLED
    return SettleResult.UNFINISHED
