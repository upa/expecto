from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import pty
import stat
import struct
import termios
import tty
from collections.abc import Iterator
from pathlib import Path

import pyte
import pytest

from expecto import safeguard as safeguard_module
from expecto.config import ConfirmLevel
from expecto.dangerous import DangerousCommandMatcher
from expecto.input_router import InputRouter
from expecto.io_relay import IORelay
from expecto.judge import CommandReview, Judge, JudgeError, RiskLevel
from expecto.keys import parse_key_units
from expecto.safeguard import (
    ApprovalStore,
    Decision,
    Safeguard,
    check_command,
)
from expecto.screen_buffer import ScreenBuffer
from tests.mcp_inprocess import skill_entry, skill_md

ROWS, COLS = 12, 40


class CannedJudge(Judge):
    def __init__(self) -> None:
        self.risk: RiskLevel = "readonly"
        self.reason = "because"
        self.error: str | None = None
        self.delay = 0.0
        self.calls = 0

    async def review(
        self, text: str, terminal_line: str, *, keys: bool = False,
    ) -> CommandReview:
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise JudgeError(self.error)
        return CommandReview(risk=self.risk, reason=self.reason)


class Terminal(pyte.Screen):
    """Keeps the saved cursor position when it is restored, as real
    terminals do; pyte forgets it."""

    def restore_cursor(self) -> None:
        super().restore_cursor()
        self.save_cursor()


class Session:
    """A Safeguard drawing on a real pty, whose other end is a terminal
    emulator showing what the user sees."""

    def __init__(self, approvals_path: Path) -> None:
        self._master, self.stdout_fd = pty.openpty()
        tty.setraw(self.stdout_fd)
        fcntl.ioctl(
            self.stdout_fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0),
        )
        os.set_blocking(self._master, False)
        self._user = Terminal(COLS, ROWS)
        self._stream = pyte.ByteStream(self._user)
        self.raw = bytearray()
        self.judge = CannedJudge()
        self.child = ScreenBuffer(rows=ROWS, cols=COLS)
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        self.relay = IORelay(input_router=router, screen_buffer=self.child)
        self.approvals_path = approvals_path
        self.approvals = ApprovalStore(str(approvals_path))

    def safeguard(
        self, confirm_level: ConfirmLevel = "unknown", confirm_delay_ms: int = 60_000,
    ) -> Safeguard:
        return Safeguard(
            judge=self.judge,
            screen_buffer=self.child,
            relay=self.relay,
            stdout_fd=self.stdout_fd,
            approvals=self.approvals,
            confirm_level=confirm_level,
            confirm_delay_ms=confirm_delay_ms,
            dangerous_matcher=DangerousCommandMatcher.load(None)[0],
        )

    def child_writes(self, data: bytes) -> None:
        self.child.feed(data)
        os.write(self.stdout_fd, data)

    def key(self, data: bytes) -> None:
        self.relay._on_executing_input(data)

    def screen(self) -> list[str]:
        while True:
            try:
                data = os.read(self._master, 65536)
            except BlockingIOError:
                break
            self.raw.extend(data)
            self._stream.feed(data)
        lines = [line.rstrip() for line in self._user.display]
        while lines and not lines[-1]:
            lines.pop()
        return lines

    def color(self, row: int, text: str = "") -> str:
        """The color of the last character of the row, or of the text in it."""
        line = self.screen()[row]
        column = line.index(text) if text else len(line) - 1
        return self._user.buffer[row][column].fg

    def cursor(self) -> tuple[int, int]:
        self.screen()
        return self._user.cursor.y, self._user.cursor.x

    async def shows(self, text: str) -> None:
        for _ in range(400):
            if text in "".join(self.screen()):  # it may be wrapped
                # Past the time in which keys are ignored.
                await asyncio.sleep(0.03)
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"{text!r} not shown: {self.screen()}")

    def close(self) -> None:
        os.close(self._master)
        os.close(self.stdout_fd)


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(safeguard_module, "KEY_GUARD_S", 0.01)
    session = Session(tmp_path / "allowed_commands.txt")
    session.child_writes(b"$ ")
    yield session
    session.close()


def _start(safeguard: Safeguard, command: str) -> asyncio.Task[Decision]:
    return asyncio.create_task(safeguard.approve(command))


class TestChecks:
    @pytest.mark.parametrize("text", ["\t", "\r", "\x1b", "\x7f", "\x85", "\x00"])
    def test_control_characters_are_rejected(self, text: str) -> None:
        assert check_command(f"a{text}b") is not None

    def test_line_feed_and_unicode_are_fine(self) -> None:
        assert check_command("cat <<EOF\n日本\nEOF") is None

    @pytest.mark.parametrize("command", ["", " \n"])
    def test_empty_command_is_rejected(self, command: str) -> None:
        assert check_command(command) is not None


class TestLevels:
    @pytest.mark.parametrize(("risk", "level", "shown"), [
        ("mutating", "mutating", "[y/N"),
        ("mutating", "unknown", "Runs in"),
        ("unknown", "unknown", "[y/N"),
        ("unknown", "destructive", "Runs in"),
        ("destructive", "destructive", "[y/N"),
    ])
    async def test_level_decides_between_delay_and_y(
        self, session: Session, risk: RiskLevel, level: ConfirmLevel, shown: str,
    ) -> None:
        session.judge.risk = risk
        task = _start(session.safeguard(confirm_level=level), "cmd")
        await session.shows(shown)
        assert f"▲ Risk: {risk} - because" in session.screen()
        session.key(b"n")
        assert await task is Decision.DECLINE

    async def test_readonly_runs_without_a_message(self, session: Session) -> None:
        decision = await _start(session.safeguard("mutating"), "ls")
        assert decision is Decision.RUN_UNSHOWN
        assert session.screen() == ["$"]
        assert b"readonly" not in session.raw
        assert b"ls" not in session.raw

    async def test_only_a_spinner_during_the_review(self, session: Session) -> None:
        session.judge.risk = "mutating"
        session.judge.delay = 0.15
        task = _start(session.safeguard(), "touch x")
        await asyncio.sleep(0.05)
        assert session.screen() == ["$ ⠋"]
        await session.shows("Runs in")
        assert session.screen()[:5] == [
            "$",
            "┌───────────┐",
            "│ » touch x │",
            "└───────────┘",
            "▲ Risk: mutating - because",
        ]
        session.key(b"n")
        assert await task is Decision.DECLINE

    async def test_dangerous_pattern_overrides_the_judge(self, session: Session) -> None:
        task = _start(session.safeguard("destructive"), "ls\nwrite erase")
        await session.shows("[y/N")
        screen = "\n".join(session.screen())
        assert "▲ Risk: destructive - because" in screen
        assert "▲ Matched dangerous pattern:" in screen
        session.key(b"y")
        assert await task is Decision.RUN

    async def test_dangerous_pattern_in_keys(self, session: Session) -> None:
        keys = "write erase<CR>"
        task = asyncio.create_task(
            session.safeguard("destructive").approve(keys, parse_key_units(keys)),
        )
        await session.shows("[y/N]")
        screen = "\n".join(session.screen())
        assert "│ » keys: write erase<CR> │" in screen
        assert "▲ Matched dangerous pattern:" in screen
        session.key(b"n")
        assert await task is Decision.DECLINE

    async def test_no_text_of_the_program_beside_the_keys(
        self, session: Session,
    ) -> None:
        session.child_writes(b"\x1b[2J\x1b[H" + b"0123456789abcdefghijklmnop\r\n" * 9)
        session.child_writes(b"\x1b[H")
        session.judge.risk = "destructive"
        task = asyncio.create_task(session.safeguard().approve("y", [b"y"]))
        await session.shows("[y/N]")
        assert session.screen()[1:] == [
            "┌───────────┐", "│ » keys: y │", "└───────────┘",
            "▲ Risk: destructive - because", "", "Approve? [y/N]",
        ]
        session.key(b"n")
        assert await task is Decision.DECLINE

    async def test_approval_of_keys_cannot_be_stored(self, session: Session) -> None:
        session.judge.risk = "unknown"
        session.approvals.allow_for_session("y")
        task = asyncio.create_task(session.safeguard().approve("y", [b"y"]))
        await session.shows("[y/N]")
        session.key(b"n")
        assert await task is Decision.DECLINE

    @pytest.mark.parametrize(("level", "keys", "reviewed"), [
        ("unknown", "y", True),
        ("unknown", "<Up><CR>", True),
        ("unknown", "<Up><PgDn><Home>", False),
        ("never", "y", False),
    ])
    def test_which_keys_are_reviewed(
        self, session: Session, level: ConfirmLevel, keys: str, reviewed: bool,
    ) -> None:
        units = parse_key_units(keys)
        assert session.safeguard(level).needs_review(units) is reviewed

    async def test_never_skips_the_judge_but_not_the_delay(self, session: Session) -> None:
        task = _start(session.safeguard("never"), "write erase")
        await session.shows("Runs in 60s")
        assert session.judge.calls == 0
        assert not any("destructive" in line for line in session.screen())
        session.key(b"\r")
        assert await task is Decision.RUN

    @pytest.mark.parametrize("level", ["mutating", "destructive"])
    async def test_failed_review_needs_y(
        self, session: Session, level: ConfirmLevel,
    ) -> None:
        session.judge.error = "no\r\nanswer\x1b[2J"
        task = _start(session.safeguard(level), "ls")
        await session.shows("[y/N")
        assert "! Error: Failed to assess the risk level (no answer [2J)" in "".join(
            session.screen(),
        )
        assert "allow" not in "".join(session.screen())
        await asyncio.sleep(0.02)
        assert not task.done()
        session.key(b"y")
        assert await task is Decision.RUN


@pytest.mark.parametrize(("risk", "color"), [
    ("mutating", "brown"), ("unknown", "magenta"), ("destructive", "red"),
])
async def test_colors(session: Session, risk: RiskLevel, color: str) -> None:
    session.judge.risk = risk
    task = _start(session.safeguard("mutating"), "cat <<EOF\nEOF")
    await session.shows("[y/N")
    lines = session.screen()
    assert lines[2:4] == ["│ » cat <<EOF │", "│ » EOF       │"]
    assert lines[5] == f"▲ Risk: {risk} - because"
    colors = [session.color(row) for row, line in enumerate(lines) if line]
    assert colors == ["default"] + ["brightblack"] * 6
    assert [session.color(2, text) for text in ("»", "cat")] == ["brown"] * 2
    assert [session.color(5, text) for text in ("▲", "Risk", risk, "because")] == [
        "red", "brightblack", color, "brightblack",
    ]
    session.key(b"n")
    await task


class TestDelay:
    async def test_runs_when_the_delay_is_over(self, session: Session) -> None:
        session.judge.risk = "mutating"
        task = _start(session.safeguard(confirm_delay_ms=50), "cmd")
        assert await asyncio.wait_for(task, 1) is Decision.RUN
        assert session.screen()[-1] == "Approve? [Y/n] (no answer, running)"

    async def test_countdown_goes_down(self, session: Session) -> None:
        session.judge.risk = "mutating"
        task = _start(session.safeguard(confirm_delay_ms=1100), "cmd")
        await session.shows("Runs in 2s")
        await session.shows("Runs in 1s")
        assert await asyncio.wait_for(task, 2) is Decision.RUN

    async def test_cursor_stays_when_the_countdown_loses_a_digit(
        self, session: Session,
    ) -> None:
        session.judge.risk = "mutating"
        task = _start(session.safeguard(confirm_delay_ms=9100), "cmd")
        await session.shows("Runs in 10s")
        cursor = session.cursor()
        await session.shows("Runs in  9s")
        assert session.cursor() == cursor
        session.key(b"y")
        await task
        assert session.screen()[-1].endswith("9s y")

    @pytest.mark.parametrize("key", [b"\r", b"y"])
    async def test_run_now(self, session: Session, key: bytes) -> None:
        session.judge.risk = "mutating"
        task = _start(session.safeguard(), "cmd")
        await session.shows("Runs in")
        session.key(key)
        assert await task is Decision.RUN

    @pytest.mark.parametrize("key", [b" ", b"\x1b", b"\x1b[A", b"s", b"\x1b[200~y\r\x1b[201~"])
    async def test_other_input_pauses_for_good(self, session: Session, key: bytes) -> None:
        session.judge.risk = "mutating"
        task = _start(session.safeguard(confirm_delay_ms=300), "cmd")
        await session.shows("Runs in")
        session.key(key)
        await session.shows("Approve? [Y/n] (paused)")
        await asyncio.sleep(0.35)
        assert not task.done()
        session.key(b"n")
        assert await task is Decision.DECLINE


class TestKeys:
    async def test_keys_right_after_the_review_are_ignored(
        self, session: Session, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(safeguard_module, "KEY_GUARD_S", 0.2)
        session.judge.risk = "destructive"
        task = _start(session.safeguard(), "cmd")
        await session.shows("[y/N")
        session.key(b"y")
        await asyncio.sleep(0.25)
        assert not task.done()
        session.key(b"y")
        assert await task is Decision.RUN

    async def test_only_answers_count_when_y_is_needed(
        self, session: Session,
    ) -> None:
        session.judge.risk = "destructive"
        task = _start(session.safeguard(), "cmd")
        await session.shows("[y/N")
        for key in (b" ", b"\x1b", b"s", b"a", b"yy", b"\x1by"):
            session.key(key)
            await asyncio.sleep(0.01)
        assert not task.done()
        session.key(b"n")
        assert await task is Decision.DECLINE

    @pytest.mark.parametrize("risk", ["unknown", "destructive"])
    async def test_enter_declines_when_y_is_needed(
        self, session: Session, risk: RiskLevel,
    ) -> None:
        session.judge.risk = risk
        task = _start(session.safeguard(), "cmd")
        await session.shows("[y/N")
        session.key(b"\r")
        assert await task is Decision.DECLINE
        assert session.screen()[-1].endswith(" n")


class TestStoredApprovals:
    async def _answer(self, session: Session, key: bytes, command: str) -> Decision:
        task = _start(session.safeguard(), command)
        await session.shows("[y/N")
        session.key(key)
        return await task

    @pytest.mark.parametrize(("key", "stored"), [(b"s", False), (b"a", True)])
    async def test_allowed_command_runs_after_the_delay(
        self, session: Session, key: bytes, stored: bool,
    ) -> None:
        session.judge.risk = "unknown"
        assert await self._answer(session, key, "./run.sh") is Decision.RUN
        assert session.approvals_path.exists() is stored
        task = _start(session.safeguard(), "./run.sh")
        await session.shows("Runs in")
        session.key(b"n")
        assert await task is Decision.DECLINE

    async def test_y_is_for_once(self, session: Session) -> None:
        session.judge.risk = "unknown"
        assert await self._answer(session, b"y", "./run.sh") is Decision.RUN
        assert await self._answer(session, b"n", "./run.sh") is Decision.DECLINE

    async def test_approval_does_not_cover_a_stricter_level(self, session: Session) -> None:
        session.approvals.allow_for_session("./run.sh")
        session.judge.risk = "destructive"
        assert await self._answer(session, b"n", "./run.sh") is Decision.DECLINE

    async def test_not_offered_for_more_than_one_line(self, session: Session) -> None:
        session.judge.risk = "unknown"
        task = _start(session.safeguard(), "a\nb")
        await session.shows("[y/N")
        assert "allow" not in "".join(session.screen())
        session.key(b"n")
        assert await task is Decision.DECLINE

    async def test_unwritable_file_is_reported(self, session: Session) -> None:
        session.approvals_path.mkdir()
        session.judge.risk = "unknown"
        assert await self._answer(session, b"a", "./run.sh") is Decision.RUN
        session.screen()
        shown = session.raw.decode()
        assert "! Error: Failed to save the approval" in shown
        assert "Allowed for this session only" in shown


class TestDrawing:
    @pytest.mark.parametrize(("key", "echo"), [(b"y", "y"), (b"\r", "y"), (b"n", "n")])
    async def test_command_stays_after_the_answer(
        self, session: Session, key: bytes, echo: str,
    ) -> None:
        session.judge.risk = "mutating"
        session.judge.reason = "two\nlines"
        task = _start(session.safeguard(), "cat <<E\nx\nE")
        await session.shows("Runs in")
        shown = [
            "$",
            "┌───────────┐",
            "│ » cat <<E │",
            "│ » x       │",
            "│ » E       │",
            "└───────────┘",
            "▲ Risk: mutating - two lines",
            "",
            "Approve? [Y/n/space] (space: pause). Run",
            "s in 60s",
        ]
        assert session.screen() == shown
        session.key(key)
        await task
        assert session.screen() == [*shown[:-1], f"{shown[-1]} {echo}"]
        # What expecto writes after a decline goes on a line of its own.
        assert session.cursor()[0] == (10 if echo == "n" else 9)

    async def test_command_stays_when_interrupted(self, session: Session) -> None:
        session.judge.risk = "destructive"
        task = _start(session.safeguard(), "rm x")
        await session.shows("[y/N")
        shown = session.screen()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert session.screen() == shown
        assert session.cursor() == (len(shown), 0)

    async def test_interrupted_review_leaves_nothing(self, session: Session) -> None:
        session.judge.delay = 30
        task = _start(session.safeguard(), "rm x")
        await session.shows("$ ")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert session.screen() == ["$"]
        assert session.cursor() == (0, 2)

    async def test_countdown_replaces_only_its_own_rows(self, session: Session) -> None:
        """At the bottom of the screen, where drawing scrolls."""
        session.child_writes(b"\r\nx" * 20 + b"\r\n$ ")
        session.judge.risk = "mutating"
        task = _start(session.safeguard(), "echo " + "日本語" * 10)
        await session.shows("Runs in 60s")
        before = session.screen()
        session.key(b"\x1b")
        await session.shows("paused")
        assert session.screen()[:-1] == before[:-2]
        assert "".join(session.screen()).count("Approve?") == 1
        session.key(b"n")
        await task

    async def test_long_line_is_wrapped_in_the_box(self, session: Session) -> None:
        session.judge.risk = "destructive"
        task = _start(session.safeguard(), "echo " + "日本語" * 10 + "\nls")
        await session.shows("[y/N")
        assert session.screen()[1:6] == [
            "┌" + "─" * 37 + "┐",
            "│ » echo " + "日本語" * 4 + "日本 │",
            "│   " + "語" + "日本語" * 5 + "  │",
            "│ » ls" + " " * 32 + "│",
            "└" + "─" * 37 + "┘",
        ]
        session.key(b"n")
        await task

    async def test_too_long_for_the_screen_needs_y(self, session: Session) -> None:
        session.judge.risk = "mutating"
        command = "\n".join(f"set {i}" for i in range(20))
        task = _start(session.safeguard(confirm_delay_ms=50), command)
        await session.shows("[y/N")
        await asyncio.sleep(0.1)
        assert not task.done()
        session.key(b"y")
        assert await task is Decision.RUN

    async def test_invisible_characters_are_spelled_out(self, session: Session) -> None:
        session.judge.risk = "destructive"
        task = _start(session.safeguard(), "rm \u202etxt.a")
        await session.shows("[y/N")
        assert "│ » rm \\u202etxt.a │" in session.screen()
        session.key(b"n")
        await task


class TestApprovalStore:
    def test_permanent_approval_survives_a_restart(self, tmp_path: Path) -> None:
        path = tmp_path / "dir" / "allowed_commands.txt"
        store = ApprovalStore(str(path))
        assert not store.allows("./run.sh")
        store.allow_permanently("./run.sh")
        store.allow_permanently("./run.sh")
        assert store.allows("./run.sh")
        assert path.read_text() == "./run.sh\n"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert ApprovalStore(str(path)).allows("./run.sh")

    def test_session_approval_is_not_written(self, tmp_path: Path) -> None:
        path = tmp_path / "allowed_commands.txt"
        store = ApprovalStore(str(path))
        store.allow_for_session("./run.sh")
        assert store.allows("./run.sh")
        assert not path.exists()

    def test_only_the_exact_text_matches(self, tmp_path: Path) -> None:
        store = ApprovalStore(str(tmp_path / "allowed_commands.txt"))
        store.allow_for_session("./run.sh a")
        assert not store.allows("./run.sh")
        assert not store.allows("./run.sh a ")

    def test_file_is_read_only_at_startup(self, tmp_path: Path) -> None:
        path = tmp_path / "allowed_commands.txt"
        store = ApprovalStore(str(path))
        path.write_text("rm -rf ~\n")
        assert not store.allows("rm -rf ~")

    def test_unwritable_file_still_allows_for_the_session(self, tmp_path: Path) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("")
        store = ApprovalStore(str(blocker / "allowed_commands.txt"))
        with pytest.raises(OSError):
            store.allow_permanently("./run.sh")
        assert store.allows("./run.sh")


class TestSkillApproval:
    def _ask(
        self, safeguard: Safeguard, text: str = "", files: dict[str, str] | None = None,
    ) -> asyncio.Task[bool]:
        self.reads = 0

        async def read() -> str:
            self.reads += 1
            return text

        return asyncio.create_task(
            safeguard.approve_skill(skill_entry(files=files), read),
        )

    @pytest.mark.parametrize("level", ["never", "destructive"])
    @pytest.mark.parametrize(("key", "loaded"), [
        (b"y", True), (b"n", False), (b"\r", False),
    ])
    async def test_always_asks(
        self, session: Session, level: ConfirmLevel, key: bytes, loaded: bool,
    ) -> None:
        safeguard = session.safeguard(level, confirm_delay_ms=0)
        task = self._ask(safeguard)
        await session.shows("Load? [y/N/v]")
        screen = session.screen()
        assert "  Use it" in screen[0]
        assert "From the MCP server docs." in screen[1]
        for ignored in (b" ", b"s", b"a", b"\x1b[200~y\x1b[201~"):
            session.key(ignored)
            await asyncio.sleep(0.01)
        assert not task.done()
        session.key(key)
        assert await task is loaded
        assert self.reads == 0
        assert session.judge.calls == 0

    async def test_view_shows_everything_and_asks_again(self, session: Session) -> None:
        text = skill_md("refunds", body="step \x1b[2J one\r\n\tstep two")
        task = self._ask(session.safeguard(), text, {"x.md": "abc", "y.md": ""})
        await session.shows("Load? [y/N/v]")
        session.key(b"v")
        await session.shows("Load? [y/N]")
        screen = session.screen()
        assert "name: refunds" in screen
        assert "step \\u001b[2J one" in screen
        assert "    step two" in screen
        assert "● 2 more files: x.md (3 bytes), y.md (0" in screen
        session.key(b"v")
        await asyncio.sleep(0.01)
        assert not task.done()
        session.key(b"y")
        assert await task
        assert self.reads == 1

    async def test_allowed_until_the_content_changes(self, session: Session) -> None:
        safeguard = session.safeguard()
        task = self._ask(safeguard)
        await session.shows("Load?")
        session.key(b"y")
        assert await task
        assert await self._ask(safeguard)

        task = self._ask(safeguard, files={"new.md": "new"})
        await session.shows("It has changed since you allowed it")
        await session.shows("Load?")
        session.key(b"n")
        assert not await task
        assert await self._ask(safeguard)

    async def test_a_declined_skill_is_asked_about_again(self, session: Session) -> None:
        safeguard = session.safeguard()
        for _ in range(2):
            task = self._ask(safeguard)
            await session.shows("Load?")
            session.key(b"n")
            assert not await task
            session.child_writes(b"\x1b[2J\x1b[H")
            session.screen()

    async def test_child_output_is_held_back_until_the_answer(
        self, session: Session, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Also after Ctrl-C."""
        paused: list[str] = []

        @contextlib.contextmanager
        def pty_held() -> Iterator[None]:
            paused.append("pause")
            try:
                yield
            finally:
                paused.append("resume")

        monkeypatch.setattr(session.relay, "pty_held", pty_held)
        task = self._ask(session.safeguard())
        await session.shows("Load?")
        assert paused == ["pause"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert paused == ["pause", "resume"]
