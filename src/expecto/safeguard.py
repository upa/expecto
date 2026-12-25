from __future__ import annotations

import asyncio
import contextlib
import enum
import math
import unicodedata
from typing import TYPE_CHECKING, Protocol

from expecto.command_preview import CommandPreview
from expecto.fdio import write_all
from expecto.judge import RISK_LEVELS, CommandReview, JudgeError, stricter
from expecto.style import SPINNER_INTERVAL_S, sgr, spinner_frame

if TYPE_CHECKING:
    from expecto.approvals import ApprovalStore
    from expecto.config import ConfirmLevel
    from expecto.dangerous import DangerousCommandMatcher
    from expecto.io_relay import IORelay
    from expecto.judge import RiskLevel
    from expecto.screen_buffer import ScreenBuffer

# Keys are ignored for this long after the confirmation appears, so that
# key repeat does not answer it.
KEY_GUARD_S = 0.3

_REASON_MAX_CHARS = 400
_ERROR_MAX_CHARS = 120

_ENTER_KEYS = frozenset({b"\r", b"\n"})
_YES_KEYS = frozenset({b"y", b"Y"})
_NO_KEYS = frozenset({b"n", b"N"})
_SESSION_KEYS = frozenset({b"s", b"S"})
_PERMANENT_KEYS = frozenset({b"a", b"A"})


class Decision(enum.Enum):
    RUN_UNSHOWN = "run without having shown the commands"
    RUN = "run"
    DECLINE = "decline"


class CommandReviewer(Protocol):
    """The judge, as seen by the Safeguard."""

    async def review(
        self, commands: list[str], terminal_line: str,
    ) -> CommandReview: ...


def check_commands(commands: list[str]) -> str | None:
    """Why these commands cannot be typed as reviewed, or None."""
    if not commands:
        return "the list of commands is empty"
    for command in commands:
        for ch in command:
            if ch != "\n" and unicodedata.category(ch) == "Cc":
                return (
                    f"control character U+{ord(ch):04X} in {command!r}: only "
                    "line feeds are allowed in commands"
                )
    return None


def _one_line(text: str, max_chars: int = _REASON_MAX_CHARS) -> str:
    """Text from an LLM or a backend, made safe to show in one line."""
    cleaned = "".join(
        " " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch
        for ch in text
    )
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_chars:
        return cleaned[:max_chars] + "..."
    return cleaned


class Safeguard:
    """Decides whether reviewed commands may be typed (docs/Execution.md §6).

    Commands that are not read-only are listed on the terminal, and the
    list stays there. The child's output is held back until the decision,
    so nothing disturbs the countdown."""

    def __init__(
        self,
        judge: CommandReviewer,
        screen_buffer: ScreenBuffer,
        relay: IORelay,
        stdout_fd: int,
        approvals: ApprovalStore,
        confirm_level: ConfirmLevel = "unknown",
        confirm_delay_ms: int = 10000,
        dangerous_matcher: DangerousCommandMatcher | None = None,
    ) -> None:
        self._judge = judge
        self._screen = screen_buffer
        self._relay = relay
        self._stdout_fd = stdout_fd
        self._approvals = approvals
        self._confirm_level: ConfirmLevel = confirm_level
        self._confirm_delay_s: float = confirm_delay_ms / 1000
        self._dangerous_matcher = dangerous_matcher

    async def approve(self, commands: list[str]) -> Decision:
        """Decide whether to type the commands. Ctrl-C arrives as
        cancellation."""
        preview = CommandPreview(self._stdout_fd, commands)
        self._relay.pause_pty()
        try:
            decision = await self._decide(commands, preview)
            if decision is Decision.DECLINE:
                preview.end_line()
            return decision
        except asyncio.CancelledError:
            preview.end_line()
            raise
        finally:
            self._relay.resume_pty()

    async def _decide(self, commands: list[str], preview: CommandPreview) -> Decision:
        if self._confirm_level == "never":
            return await self._confirm_unless_stopped(preview, [])

        matched = self._match_dangerous(commands)
        risk: RiskLevel = "readonly" if matched is None else "destructive"
        needs_yes = False
        can_store = False
        try:
            review = await self._review(commands)
        except JudgeError as exc:
            cause = _one_line(str(exc), _ERROR_MAX_CHARS)
            notes = [f"! Error: Failed to assess the risk level ({cause})"]
            needs_yes = True
        else:
            risk = stricter(risk, review.risk)
            if risk == "readonly":
                return Decision.RUN_UNSHOWN
            reason = _one_line(review.reason)
            notes = [f"! Risk: {risk} - {reason}" if reason else f"! Risk: {risk}"]
            if self._at_confirm_level(risk):
                can_store = (
                    risk == "unknown" and len(commands) == 1 and "\n" not in commands[0]
                )
                needs_yes = not (can_store and self._approvals.allows(commands[0]))
        if matched is not None:
            notes.append(f"! Matched dangerous pattern: {_one_line(matched)}")

        # A list too long to be shown at once needs an answer.
        if needs_yes or not preview.fits(
            [*notes, "", self._countdown_line(self._confirm_delay_s)],
        ):
            return await self._confirm_yes(
                preview, notes, commands[0] if can_store else None,
            )
        return await self._confirm_unless_stopped(preview, notes)

    def _match_dangerous(self, commands: list[str]) -> str | None:
        if self._dangerous_matcher is None:
            return None
        for command in commands:
            matched = self._dangerous_matcher.match(command)
            if matched is not None:
                return matched
        return None

    def _at_confirm_level(self, risk: RiskLevel) -> bool:
        if self._confirm_level == "never":
            return False
        return RISK_LEVELS.index(risk) >= RISK_LEVELS.index(self._confirm_level)

    async def _review(self, commands: list[str]) -> CommandReview:
        """Ask the judge, with a spinner at the cursor."""
        write_all(self._stdout_fd, b"\x1b7" + spinner_frame(0))
        spinner = asyncio.get_running_loop().create_task(self._spin())
        try:
            return await self._judge.review(commands, self._screen.get_cursor_line())
        finally:
            spinner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await spinner
            write_all(self._stdout_fd, b"\x1b8\x1b[J")

    async def _spin(self) -> None:
        index = 0
        while True:
            await asyncio.sleep(SPINNER_INTERVAL_S)
            index += 1
            write_all(self._stdout_fd, b"\x1b8" + spinner_frame(index))

    # --- confirmation ---

    def _countdown_line(self, remaining_s: float) -> str:
        # Padded, so that the cursor stays in place as digits disappear.
        width = len(str(math.ceil(self._confirm_delay_s)))
        seconds = f"{math.ceil(remaining_s):{width}d}"
        return f"Approve? [Y/n/space] (space: pause). Runs in {seconds}s "

    async def _confirm_unless_stopped(
        self, preview: CommandPreview, notes: list[str],
    ) -> Decision:
        """Run after the delay. Not only the space key pauses it, but any
        key without another meaning: whoever presses one in a hurry wants
        the commands not to run."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._confirm_delay_s
        preview.draw([*notes, "", self._countdown_line(self._confirm_delay_s)])
        await asyncio.sleep(min(KEY_GUARD_S, self._confirm_delay_s))

        paused = False
        while True:
            timeout: float | None = None
            if not paused:
                remaining = max(deadline - loop.time(), 0.0)
                if remaining == 0:
                    preview.replace_last_line("Approve? [Y/n] (no answer, running)")
                    return Decision.RUN
                preview.replace_last_line(self._countdown_line(remaining))
                # Wake up when the number of whole seconds shown changes.
                timeout = remaining - (math.ceil(remaining) - 1)
            try:
                key = await asyncio.wait_for(self._relay.next_key(), timeout)
            except TimeoutError:
                continue
            if key in _YES_KEYS | _ENTER_KEYS:
                preview.echo_answer("y")
                return Decision.RUN
            if key in _NO_KEYS:
                preview.echo_answer("n")
                return Decision.DECLINE
            if not paused:
                paused = True
                preview.replace_last_line("Approve? [Y/n] (paused) ")

    async def _confirm_yes(
        self, preview: CommandPreview, notes: list[str], storable: str | None,
    ) -> Decision:
        """Wait for an answer; Enter declines. storable is the command that
        may be allowed beyond this once, None when nothing may."""
        question = (
            "Approve? [y/N] " if storable is None
            else "Approve? [y/N/s/a] (s: allow this session, a: always allow) "
        )
        preview.draw([*notes, "", question])
        await asyncio.sleep(KEY_GUARD_S)

        while True:
            key = await self._relay.next_key()
            if key in _YES_KEYS:
                preview.echo_answer("y")
                return Decision.RUN
            if key in _NO_KEYS | _ENTER_KEYS:
                preview.echo_answer("n")
                return Decision.DECLINE
            if storable is None:
                continue
            if key in _SESSION_KEYS:
                self._approvals.allow_for_session(storable)
                preview.echo_answer("s")
                return Decision.RUN
            if key in _PERMANENT_KEYS:
                preview.echo_answer("a")
                try:
                    self._approvals.allow_permanently(storable)
                except OSError as exc:
                    write_all(
                        self._stdout_fd,
                        f"\r\n{sgr()}[expecto: allowed for this session only: "
                        f"{exc}]\x1b[0m".encode(),
                    )
                return Decision.RUN
