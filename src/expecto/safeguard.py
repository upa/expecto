from __future__ import annotations

import asyncio
import enum
import math
import os
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from expecto.fdio import write_all
from expecto.judge import RISK_LEVELS, JudgeError, stricter
from expecto.keys import MOVEMENT_KEYS
from expecto.query_ui import display_width
from expecto.style import (
    Mark,
    is_hidden,
    one_line,
    sgr,
    show,
    spinner,
    terminal_size,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from expecto.config import ConfirmLevel
    from expecto.dangerous import DangerousCommandMatcher
    from expecto.io_relay import IORelay
    from expecto.judge import Judge, RiskLevel
    from expecto.mcp_client import MCPSkill
    from expecto.screen_buffer import ScreenBuffer

# Keys are ignored for this long after the confirmation appears, so that
# key repeat does not answer it.
KEY_GUARD_S = 0.3

_REASON_MAX_CHARS = 400
_ERROR_MAX_CHARS = 120


def check_command(command: str) -> str | None:
    """Why this command cannot be typed as reviewed, or None."""
    if not command.strip():
        return "the command is empty"
    for ch in command:
        if ch != "\n" and unicodedata.category(ch) == "Cc":
            return (
                f"control character U+{ord(ch):04X} in {command!r}: only "
                "line feeds are allowed in a command"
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


def _visible(text: str) -> str:
    """Spell out hidden characters, so that the user sees what will be
    typed."""
    return "".join(f"\\u{ord(ch):04x}" if is_hidden(ch) else ch for ch in text)


def _wrap(text: str, cols: int) -> list[str]:
    """The rows that text occupies when written from the left margin."""
    rows, col = [""], 0
    for ch in text:
        width = display_width(ch)
        if col + width > cols:
            rows.append("")
            col = 0
        rows[-1] += ch
        col += width
    return rows


def _answer(key: bytes, enter: bytes) -> bytes:
    return enter if key in (b"\r", b"\n") else key.lower()


@dataclass(frozen=True)
class _Line:
    """A line in parts, each a role of Colors and its text."""

    parts: tuple[tuple[str, str], ...]

    @property
    def text(self) -> str:
        return "".join(text for _, text in self.parts)


def _line(text: str, role: str = "text") -> _Line:
    return _Line(((role, text),))


def _risk_line(text: str, level: str = "", reason: str = "") -> _Line:
    """Only the mark and the risk level stand out."""
    mark = (Mark.RISK.role, f"{Mark.RISK} ")
    return _Line((mark, ("text", text), (level or "text", level), ("text", reason)))


def _write_lines(fd: int, lines: list[_Line], control: str = "") -> None:
    text = "\r\n".join(
        "".join(sgr(role) + text for role, text in line.parts if text) for line in lines
    )
    write_all(fd, f"{control}{text}\x1b[0m".encode())


def _boxed(command: str, cols: int) -> list[_Line]:
    """A command in a box. The mark tells its lines from wrapped rows."""
    mark = f"{Mark.ACTION} "
    inner = max(cols - len("│ ") - len(mark) - len(" │"), 2)
    rows = [
        (" " * len(mark) if index else mark, row)
        for line in command.split("\n")
        for index, row in enumerate(_wrap(_visible(line), inner))
    ]
    width = max(display_width(row) for _, row in rows)
    rule = "─" * (len(mark) + width + 2)
    return [
        _line(f"┌{rule}┐"),
        *(
            _Line((
                ("text", "│ "),
                (Mark.ACTION.role, lead + row),
                ("text", " " * (width - display_width(row)) + " │"),
            ))
            for lead, row in rows
        ),
        _line(f"└{rule}┘"),
    ]


def _skill_lines(text: str) -> list[_Line]:
    """The whole SKILL.md, as shown."""
    return [
        _line(_visible(line.expandtabs(4)))
        for line in text.strip().replace("\r\n", "\n").split("\n")
    ]


def _other_files(files: dict[str, int]) -> str:
    names = ", ".join(f"{_visible(path)} ({size} bytes)" for path, size in files.items())
    return f"{len(files)} more file{'s' if len(files) > 1 else ''}: {names}"


class _CommandPreview:
    """A command, or keys, awaiting the user's decision, shown below the
    cursor's line with a footer. It stays on the screen; only the footer's
    last line changes while the user decides."""

    def __init__(self, stdout_fd: int, command: str) -> None:
        self._stdout_fd = stdout_fd
        self._command = command
        self._last_line = ""

    def fits(self, footer: list[_Line]) -> bool:
        """Whether the whole command and this footer show at once."""
        screen_rows, cols = terminal_size(self._stdout_fd)
        lines = _boxed(self._command, cols) + footer
        return sum(len(_wrap(line.text, cols)) for line in lines) <= screen_rows

    def draw(self, footer: list[_Line]) -> None:
        lines = _boxed(self._command, terminal_size(self._stdout_fd)[1]) + footer
        _write_lines(self._stdout_fd, lines, control="\r\n\x1b[J")
        self._last_line = footer[-1].text

    def replace_last_line(self, line: str) -> None:
        up = len(_wrap(self._last_line, terminal_size(self._stdout_fd)[1])) - 1
        control = "\r" + (f"\x1b[{up}A" if up else "") + "\x1b[J"
        _write_lines(self._stdout_fd, [_line(line)], control)
        self._last_line = line

    def end_line(self) -> None:
        """Move to a new line, if the command has been drawn."""
        if self._last_line:
            write_all(self._stdout_fd, b"\r\n")


class Decision(enum.Enum):
    RUN_UNSHOWN = "run without having shown the command"
    RUN = "run"
    DECLINE = "decline"


class Safeguard:
    """Decides whether a command or keys may be typed (docs/Safeguard.md)
    and whether a skill from an MCP server may be loaded
    (docs/Extensions.md)."""

    def __init__(
        self,
        judge: Judge,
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
        # The content of each allowed skill, by server and URI.
        self._allowed_skills: dict[tuple[str, str], frozenset[tuple[str, str]]] = {}

    def needs_review(self, keys: list[bytes]) -> bool:
        """Whether these keys of send_keys go through approve()."""
        return self._confirm_level != "never" and not MOVEMENT_KEYS.issuperset(keys)

    async def approve(self, text: str, keys: list[bytes] | None = None) -> Decision:
        """Decide whether to type a command, or the keys that text spells.
        Ctrl-C arrives as cancellation."""
        preview = _CommandPreview(
            self._stdout_fd, text if keys is None else f"keys: {text}",
        )
        with self._relay.pty_held():
            try:
                decision = await self._decide(text, keys, preview)
            except asyncio.CancelledError:
                preview.end_line()
                raise
            if decision is Decision.DECLINE:
                preview.end_line()
            return decision

    async def _decide(
        self, text: str, keys: list[bytes] | None, preview: _CommandPreview,
    ) -> Decision:
        level = self._confirm_level
        if level == "never":
            return await self._confirm(preview, [], needs_yes=False)

        typed = text if keys is None else b"".join(keys).decode()
        matched = self._dangerous_matcher.match(typed)
        storable: str | None = None
        try:
            async with spinner(self._stdout_fd):
                review = await self._judge.review(
                    text, self._screen.get_cursor_line(), keys=keys is not None,
                )
        except JudgeError as exc:
            cause = one_line(str(exc), _ERROR_MAX_CHARS)
            note = _line(
                f"{Mark.PROBLEM} Error: Failed to assess the risk level ({cause})",
                Mark.PROBLEM.role,
            )
            needs_yes = True
        else:
            risk: RiskLevel = stricter(
                review.risk, "readonly" if matched is None else "destructive",
            )
            if risk == "readonly":
                return Decision.RUN_UNSHOWN
            reason = one_line(review.reason, _REASON_MAX_CHARS)
            note = _risk_line("Risk: ", risk, f" - {reason}" if reason else "")
            needs_yes = RISK_LEVELS.index(risk) >= RISK_LEVELS.index(level)
            if needs_yes and risk == "unknown" and keys is None and "\n" not in text:
                storable = text
                needs_yes = not self._approvals.allows(text)
        notes = [note]
        if matched is not None:
            pattern = one_line(matched, _REASON_MAX_CHARS)
            notes.append(_risk_line(f"Matched dangerous pattern: {pattern}"))

        # A command too long to be shown at once needs an answer.
        countdown = _line(self._countdown_line(self._confirm_delay_s))
        if not preview.fits([*notes, _line(""), countdown]):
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
        notes: list[_Line],
        needs_yes: bool,
        storable: str | None = None,
    ) -> Decision:
        """Show the command and wait for an answer. Unless needs_yes, it
        runs after the delay. storable is the command that may be allowed
        beyond this once, None when nothing may."""
        if not needs_yes:
            answer = await self._count_down(preview, notes)
        else:
            answers = (b"y", b"n")
            question = "Approve? [y/N] "
            if storable is not None:
                answers = (b"y", b"n", b"s", b"a")
                question = "Approve? [y/N/s/a] (s: allow this session, a: always allow) "
            preview.draw([*notes, _line(""), _line(question)])
            await asyncio.sleep(KEY_GUARD_S)
            answer = await self._next_answer(answers, enter=b"n")
        if answer is None:
            return Decision.RUN
        _write_lines(self._stdout_fd, [_line(answer.decode())])
        if storable is not None and answer in (b"s", b"a"):
            self._store_approval(storable, permanently=answer == b"a")
        return Decision.DECLINE if answer == b"n" else Decision.RUN

    async def _count_down(
        self, preview: _CommandPreview, notes: list[_Line],
    ) -> bytes | None:
        """Show the command and the countdown. Returns the user's answer,
        or None when the delay is over without one."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._confirm_delay_s
        countdown = _line(self._countdown_line(self._confirm_delay_s))
        preview.draw([*notes, _line(""), countdown])
        await asyncio.sleep(min(KEY_GUARD_S, self._confirm_delay_s))
        while (remaining := deadline - loop.time()) > 0:
            preview.replace_last_line(self._countdown_line(remaining))
            # Wake up when the number of whole seconds shown changes.
            timeout = remaining - (math.ceil(remaining) - 1)
            try:
                key = await asyncio.wait_for(self._relay.next_key(), timeout)
            except TimeoutError:
                continue
            answer = _answer(key, enter=b"y")
            if answer in (b"y", b"n"):
                return answer
            # Not only the space key pauses the countdown, but any key
            # without another meaning: whoever presses one in a hurry wants
            # the command not to run.
            preview.replace_last_line("Approve? [Y/n] (paused) ")
            return await self._next_answer((b"y", b"n"), enter=b"y")
        preview.replace_last_line("Approve? [Y/n] (no answer, running)")
        return None

    async def _next_answer(self, answers: tuple[bytes, ...], enter: bytes) -> bytes:
        """Wait for one of the answers, ignoring any other key."""
        while True:
            answer = _answer(await self._relay.next_key(), enter)
            if answer in answers:
                return answer

    async def approve_skill(
        self, skill: MCPSkill, read: Callable[[], Awaitable[str]],
    ) -> bool:
        """Ask whether to load a skill from an MCP server, unless the user
        has allowed the same content in this session. read() fetches its
        SKILL.md, only if the user wants to see it."""
        key = (skill.ref.server, skill.ref.uri)
        allowed = self._allowed_skills.get(key)
        if allowed == skill.content:
            return True
        lines = [
            _line(f"  {skill.description}"),
            _risk_line(
                f"From the MCP server {skill.ref.server}. "
                "It can make the agent run commands",
            ),
        ]
        if allowed is not None:
            lines.append(_risk_line("It has changed since you allowed it"))
        question = "Load? [y/N/v] (v: view the whole skill) "
        fd = self._stdout_fd
        with self._relay.pty_held():
            try:
                _write_lines(fd, [*lines, _line(""), _line(question)])
                await asyncio.sleep(KEY_GUARD_S)
                answer = await self._next_answer((b"y", b"n", b"v"), enter=b"n")
                if answer == b"v":
                    _write_lines(fd, [_line("v"), _line("")])
                    async with spinner(fd):
                        text = await read()
                    _write_lines(fd, _skill_lines(text))
                    if skill.files:
                        files = _other_files(skill.files)
                        show(fd, Mark.NOTICE, files, start="\r\n\r\n")
                    _write_lines(fd, [_line(""), _line(""), _line("Load? [y/N] ")])
                    await asyncio.sleep(KEY_GUARD_S)
                    answer = await self._next_answer((b"y", b"n"), enter=b"n")
                _write_lines(fd, [_line(answer.decode())])
            finally:
                write_all(fd, b"\r\n")
        if answer == b"n":
            return False
        self._allowed_skills[key] = skill.content
        return True

    def _store_approval(self, command: str, permanently: bool) -> None:
        if not permanently:
            self._approvals.allow_for_session(command)
            return
        try:
            self._approvals.allow_permanently(command)
        except OSError as exc:
            show(
                self._stdout_fd, Mark.PROBLEM,
                f"Error: Failed to save the approval ({exc}). "
                "Allowed for this session only",
            )
