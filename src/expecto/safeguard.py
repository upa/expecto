from __future__ import annotations

import asyncio
import enum
import math
import os
import re
import unicodedata
from typing import TYPE_CHECKING, Protocol

from expecto.fdio import write_all
from expecto.judge import RISK_LEVELS, CommandReview, JudgeError, stricter
from expecto.query_ui import display_width
from expecto.style import sgr, spinner

if TYPE_CHECKING:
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

# Signs that a command failed or waits for input, so that the commands
# after it are not typed. The list need not be complete: a miss only means
# that the next command is typed, and a false match only returns control to
# the LLM early.
_ERROR_PATTERNS: list[str] = [
    r"\bcommand not found\b",
    r"\bunknown command\b",
    r"\bno such file or directory\b",
    r"\bpermission denied\b",
    r"\boperation not permitted\b",
    r"\bsyntax error\b",
    r"\bconnection (refused|timed out|reset|closed)\b",
    r"\bcould not resolve\b",
    r"\bhost key verification failed\b",
    r"^\s*%\s*(invalid|incomplete|ambiguous|unknown|unrecognized|error|bad)\b",
    r"^\s*(\S+: )*(error|fatal|fatal error)(:|\[)",
    r"^make(\[\d+\])?: \*\*\*",
    r"^Traceback \(most recent call last\):",
]

# Matched against the line the cursor is on.
_INPUT_PROMPT_PATTERNS: list[str] = [
    r"\b(password|passphrase|passcode)\b[^:]*:\s*$",
    r"[\[(]\s*y(es)?\s*/\s*n(o)?\b[^\])]*[\])]",
    r"\[confirm\]",
    r"-+\s*\(?more\b.*-+",
    r"^\(END\)",
    r"^>\s*$",
]

_ERRORS = re.compile("|".join(_ERROR_PATTERNS), re.IGNORECASE | re.MULTILINE)
_INPUT_PROMPTS = re.compile("|".join(_INPUT_PROMPT_PATTERNS), re.IGNORECASE)


def stop_reason(output: str, cursor_line: str) -> str | None:
    """Why the next command should not be typed after this output, or
    None. `output` starts with the line that echoes the command."""
    _, _, produced = output.partition("\n")
    if _ERRORS.search(produced):
        return "error message detected"
    if _INPUT_PROMPTS.search(cursor_line):
        return "input prompt detected"
    return None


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


class ApprovalStore:
    """Commands the user has allowed for the session or permanently.

    The file is read only here, at startup, so that a command that writes
    to it approves nothing within the session."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._stored: set[str] = set()
        try:
            with open(path, encoding="utf-8") as f:
                self._stored = {line.rstrip("\n") for line in f} - {""}
        except (OSError, UnicodeDecodeError):
            pass
        self._allowed: set[str] = set(self._stored)

    def allows(self, command: str) -> bool:
        return command in self._allowed

    def allow_for_session(self, command: str) -> None:
        self._allowed.add(command)

    def allow_permanently(self, command: str) -> None:
        """Raises OSError when the file cannot be written; the command is
        then allowed for the session only."""
        self._allowed.add(command)
        if command in self._stored:
            return
        os.makedirs(os.path.dirname(self._path) or ".", mode=0o700, exist_ok=True)
        fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with open(fd, "a", encoding="utf-8") as f:
            os.fchmod(fd, 0o600)
            f.write(command + "\n")
        self._stored.add(command)


def _is_hidden(ch: str) -> bool:
    """Whether a character shows nothing or reorders the text around it."""
    return unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp")


def _visible(text: str) -> str:
    """Spell out hidden characters, so that the user sees what will be
    typed."""
    return "".join(f"\\u{ord(ch):04x}" if _is_hidden(ch) else ch for ch in text)


def _one_line(text: str, max_chars: int) -> str:
    """Text from an LLM or a backend, made safe to show in one line."""
    cleaned = "".join(" " if _is_hidden(ch) else ch for ch in text)
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= max_chars else cleaned[:max_chars] + "..."


def _rows(text: str, cols: int) -> int:
    """Rows that text occupies when written from the left margin."""
    rows, col = 1, 0
    for ch in text:
        width = display_width(ch)
        if col + width > cols:
            rows += 1
            col = 0
        col += width
    return rows


class _CommandPreview:
    """Commands awaiting the user's decision, listed below the cursor's
    line with a footer. The list stays on the screen; only the footer's
    last line changes while the user decides."""

    def __init__(self, stdout_fd: int, commands: list[str]) -> None:
        self._stdout_fd = stdout_fd
        self._lines: list[str] = []
        for command in commands:
            first, *rest = command.split("\n")
            self._lines.append("▸ " + _visible(first))
            self._lines.extend("  " + _visible(line) for line in rest)
        self._last_line = ""

    def fits(self, footer: list[str]) -> bool:
        """Whether the whole list and this footer show at once."""
        screen_rows, cols = self._screen_size()
        return sum(_rows(line, cols) for line in self._lines + footer) <= screen_rows

    def draw(self, footer: list[str]) -> None:
        self._write("\r\n", "\r\n".join(self._lines + footer))
        self._last_line = footer[-1]

    def replace_last_line(self, line: str) -> None:
        up = _rows(self._last_line, self._screen_size()[1]) - 1
        self._write("\r" + (f"\x1b[{up}A" if up else "") + "\x1b[J", line)
        self._last_line = line

    def echo_answer(self, answer: str) -> None:
        self._write("", answer)

    def end_line(self) -> None:
        """Move to a new line, if the list has been drawn."""
        if self._last_line:
            write_all(self._stdout_fd, b"\r\n")

    def _screen_size(self) -> tuple[int, int]:
        try:
            size = os.get_terminal_size(self._stdout_fd)
        except OSError:
            return 24, 80
        return size.lines or 24, size.columns or 80

    def _write(self, control: str, text: str) -> None:
        write_all(self._stdout_fd, f"{control}{sgr()}{text}\x1b[0m".encode())


class Decision(enum.Enum):
    RUN_UNSHOWN = "run without having shown the commands"
    RUN = "run"
    DECLINE = "decline"


class CommandReviewer(Protocol):
    """The judge, as seen by the Safeguard."""

    async def review(
        self, commands: list[str], terminal_line: str,
    ) -> CommandReview: ...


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
        confirm_level: ConfirmLevel,
        confirm_delay_ms: int,
        dangerous_matcher: DangerousCommandMatcher,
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
        preview = _CommandPreview(self._stdout_fd, commands)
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

    async def _decide(self, commands: list[str], preview: _CommandPreview) -> Decision:
        level = self._confirm_level
        if level == "never":
            return await self._confirm(preview, [], needs_yes=False)

        matched = next(filter(None, map(self._dangerous_matcher.match, commands)), None)
        storable: str | None = None
        try:
            async with spinner(self._stdout_fd):
                review = await self._judge.review(
                    commands, self._screen.get_cursor_line(),
                )
        except JudgeError as exc:
            cause = _one_line(str(exc), _ERROR_MAX_CHARS)
            notes = [f"! Error: Failed to assess the risk level ({cause})"]
            needs_yes = True
        else:
            risk: RiskLevel = stricter(
                review.risk, "readonly" if matched is None else "destructive",
            )
            if risk == "readonly":
                return Decision.RUN_UNSHOWN
            reason = _one_line(review.reason, _REASON_MAX_CHARS)
            notes = [f"! Risk: {risk} - {reason}" if reason else f"! Risk: {risk}"]
            needs_yes = RISK_LEVELS.index(risk) >= RISK_LEVELS.index(level)
            if (
                needs_yes and risk == "unknown"
                and len(commands) == 1 and "\n" not in commands[0]
            ):
                storable = commands[0]
                needs_yes = not self._approvals.allows(storable)
        if matched is not None:
            pattern = _one_line(matched, _REASON_MAX_CHARS)
            notes.append(f"! Matched dangerous pattern: {pattern}")

        # A list too long to be shown at once needs an answer.
        if not preview.fits([*notes, "", self._countdown_line(self._confirm_delay_s)]):
            needs_yes = True
        return await self._confirm(preview, notes, needs_yes, storable)

    def _countdown_line(self, remaining_s: float) -> str:
        # Padded, so that the cursor stays in place as digits disappear.
        width = len(str(math.ceil(self._confirm_delay_s)))
        seconds = f"{math.ceil(remaining_s):{width}d}"
        return f"Approve? [Y/n/space] (space: pause). Runs in {seconds}s "

    async def _confirm(
        self,
        preview: _CommandPreview,
        notes: list[str],
        needs_yes: bool,
        storable: str | None = None,
    ) -> Decision:
        """Show the commands and wait for an answer. Unless needs_yes, they
        run after the delay. storable is the command that may be allowed
        beyond this once, None when nothing may."""
        loop = asyncio.get_running_loop()
        deadline: float | None = None
        guard_s = KEY_GUARD_S
        if not needs_yes:
            deadline = loop.time() + self._confirm_delay_s
            guard_s = min(guard_s, self._confirm_delay_s)
            question = self._countdown_line(self._confirm_delay_s)
        elif storable is None:
            question = "Approve? [y/N] "
        else:
            question = "Approve? [y/N/s/a] (s: allow this session, a: always allow) "
        preview.draw([*notes, "", question])
        await asyncio.sleep(guard_s)

        while True:
            timeout: float | None = None
            if deadline is not None:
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

            answer = key.lower()
            if key in (b"\r", b"\n"):
                answer = b"n" if needs_yes else b"y"
            if answer in (b"y", b"n"):
                preview.echo_answer(answer.decode())
                return Decision.RUN if answer == b"y" else Decision.DECLINE
            if needs_yes and storable is not None and answer in (b"s", b"a"):
                preview.echo_answer(answer.decode())
                self._store_approval(storable, permanently=answer == b"a")
                return Decision.RUN
            # Not only the space key pauses the countdown, but any key
            # without another meaning: whoever presses one in a hurry wants
            # the commands not to run.
            if deadline is not None:
                deadline = None
                preview.replace_last_line("Approve? [Y/n] (paused) ")

    def _store_approval(self, command: str, permanently: bool) -> None:
        if not permanently:
            self._approvals.allow_for_session(command)
            return
        try:
            self._approvals.allow_permanently(command)
        except OSError as exc:
            write_all(
                self._stdout_fd,
                f"\r\n{sgr()}[expecto: allowed for this session only: "
                f"{exc}]\x1b[0m".encode(),
            )
