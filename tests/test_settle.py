from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import pytest

from expecto.pty_manager import PTYManager
from expecto.screen_buffer import ScreenBuffer
from expecto.settle import SettleResult, ShellState, wait_finish, wait_settle

READY = b"\x1b[?2004h$ "
RUNNING = b"\x1b[?2004l"


class TestWaitSettle:
    async def test_settles_when_no_output(self) -> None:
        event = asyncio.Event()
        result = await wait_settle(event, settle_ms=10, settle_timeout_ms=1000)
        assert result == SettleResult.SETTLED

    async def test_output_resets_idle_timer(self) -> None:
        event = asyncio.Event()

        async def produce_bursts() -> None:
            for _ in range(3):
                await asyncio.sleep(0.01)
                event.set()

        producer = asyncio.create_task(produce_bursts())
        loop = asyncio.get_running_loop()
        start = loop.time()
        result = await wait_settle(event, settle_ms=30, settle_timeout_ms=5000)
        await producer
        assert result == SettleResult.SETTLED
        # Settled only after the last burst (~30ms) plus the idle window,
        # not after the initial 10ms of silence.
        assert loop.time() - start >= 0.05

    async def test_timeout_when_output_keeps_flowing(self) -> None:
        event = asyncio.Event()
        stop = False

        async def keep_producing() -> None:
            while not stop:
                event.set()
                await asyncio.sleep(0.005)

        producer = asyncio.create_task(keep_producing())
        result = await wait_settle(event, settle_ms=100, settle_timeout_ms=30)
        stop = True
        await producer
        assert result == SettleResult.UNFINISHED

    async def test_output_from_before_the_call_does_not_count(self) -> None:
        # The coroutine owns clearing the event: a leftover set() from
        # before the command must not defer settling.
        event = asyncio.Event()
        event.set()
        result = await wait_settle(event, settle_ms=10, settle_timeout_ms=50)
        assert result == SettleResult.SETTLED


class Terminal:
    """A screen and the event the relay pump sets for each output."""

    def __init__(self) -> None:
        self.screen = ScreenBuffer()
        self.output_seen = asyncio.Event()

    def feed(self, data: bytes) -> None:
        self.screen.feed(data)
        self.output_seen.set()

    async def finish(
        self, settle_ms: int = 40, settle_timeout_ms: int = 5000, typed: bool = True,
    ) -> tuple[SettleResult, float]:
        """The result and how long it took in seconds."""
        loop = asyncio.get_running_loop()
        start = loop.time()
        result = await wait_finish(
            self.output_seen, self.screen, settle_ms, settle_timeout_ms, typed,
        )
        return result, loop.time() - start


async def _after(delay: float, action: Callable[[bytes], None], data: bytes) -> None:
    await asyncio.sleep(delay)
    action(data)


class TestWaitFinish:
    async def test_silent_command_of_a_shell(self) -> None:
        term = Terminal()
        term.feed(b"$ sleep\r\n" + RUNNING)
        task = asyncio.create_task(_after(0.2, term.feed, READY))
        result, seconds = await term.finish()
        await task
        assert result is SettleResult.FINISHED
        assert seconds >= 0.2

    async def test_output_at_the_moment_of_the_timeout(self) -> None:
        async def run(offset: float) -> SettleResult:
            term = Terminal()
            term.feed(b"$ sleep\r\n" + RUNNING)
            task = asyncio.create_task(_after(0.08 + offset, term.feed, READY))
            result, _ = await term.finish()
            await task
            return result

        results = await asyncio.gather(*(run(i * 5e-5) for i in range(200)))
        assert set(results) == {SettleResult.FINISHED}

    async def test_ready_shell_needs_only_a_short_silence(self) -> None:
        term = Terminal()
        term.feed(b"$ true\r\n" + RUNNING + READY)
        result, seconds = await term.finish(settle_ms=3000)
        assert result is SettleResult.FINISHED
        assert seconds < 1

    async def test_question_of_a_running_command(self) -> None:
        term = Terminal()
        term.feed(b"$ rm x\r\n" + RUNNING + b"rm: remove 'x'? ")
        assert (await term.finish())[0] is SettleResult.UNFINISHED

    async def test_silent_command_without_reports(self) -> None:
        """A network device: only the row of the cursor tells."""
        term = Terminal()
        term.feed(b"router# commit\r\n")
        task = asyncio.create_task(
            _after(0.2, term.feed, b"commit complete\r\nrouter# "),
        )
        result, seconds = await term.finish()
        await task
        assert result is SettleResult.SETTLED
        assert seconds >= 0.2

    async def test_full_screen_program(self) -> None:
        """It may turn bracketed paste on, and leave the cursor on an empty
        row."""
        term = Terminal()
        term.feed(RUNNING + b"\x1b[?1049h\x1b[?2004h")
        assert (await term.finish())[0] is SettleResult.SETTLED

    async def test_timeout(self) -> None:
        term = Terminal()
        term.feed(b"$ sleep\r\n" + RUNNING)
        result, _ = await term.finish(settle_ms=20, settle_timeout_ms=100)
        assert result is SettleResult.UNFINISHED

    async def test_old_text_needs_new_output(self) -> None:
        term = Terminal()
        term.screen.feed(RUNNING + b"50%")
        task = asyncio.create_task(_after(0.2, term.feed, b" 60%"))
        result, seconds = await term.finish(typed=False)
        await task
        assert result is SettleResult.UNFINISHED
        assert seconds >= 0.2

    async def test_ready_before_the_call(self) -> None:
        term = Terminal()
        term.screen.feed(READY)
        assert (await term.finish(typed=False))[0] is SettleResult.FINISHED


def _reports_state(shell: str) -> bool:
    """Whether this is a bash that turns bracketed paste on by default."""
    if shutil.which(shell) is None:
        return False
    version = subprocess.run(
        [shell, "-c", 'echo "${BASH_VERSINFO[0]} ${BASH_VERSINFO[1]}"'],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    return (int(version[0]), int(version[1])) >= (5, 1)


class PtyTerminal(Terminal):
    """A real program on a real pty."""

    def __init__(self, manager: PTYManager) -> None:
        super().__init__()
        assert manager.master_fd is not None
        self._fd: int = manager.master_fd

    def on_readable(self) -> None:
        self.feed(os.read(self._fd, 4096))

    async def run(
        self, command: bytes, settle_ms: int = 200,
    ) -> tuple[SettleResult, float]:
        self.screen.shell_state = ShellState.INIT
        os.write(self._fd, command + b"\n")
        return await self.finish(settle_ms)


@asynccontextmanager
async def _program(
    monkeypatch: pytest.MonkeyPatch, *command: str,
) -> AsyncIterator[PtyTerminal]:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("PS1", "$ ")
    manager = PTYManager()
    manager.spawn(list(command))
    assert manager.master_fd is not None and manager.child_pid is not None
    term = PtyTerminal(manager)
    loop = asyncio.get_running_loop()
    loop.add_reader(manager.master_fd, term.on_readable)
    try:
        async with asyncio.timeout(5):
            while not term.screen.get_cursor_line():
                await asyncio.sleep(0.01)
        yield term
    finally:
        loop.remove_reader(manager.master_fd)
        os.kill(manager.child_pid, signal.SIGKILL)
        manager.wait()
        manager.close()


@pytest.mark.skipif(not _reports_state("bash"), reason="needs bash 5.1 or later")
class TestBash:
    async def test_finish(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async with _program(monkeypatch, "bash", "--norc", "--noprofile") as term:
            result, seconds = await term.run(b"true", settle_ms=3000)
            assert result is SettleResult.FINISHED
            assert seconds < 1

            result, seconds = await term.run(b"sleep 0.6")
            assert result is SettleResult.FINISHED
            assert seconds >= 0.6

            result, seconds = await term.run(b"sleep 0.4\nsleep 0.4; echo end")
            assert result is SettleResult.FINISHED
            assert seconds >= 0.8
            assert "\nend\n" in term.screen.get_text()

    async def test_input_prompt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async with _program(monkeypatch, "bash", "--norc", "--noprofile") as term:
            result, _ = await term.run(b"read -p 'Name: ' x")
            assert result is SettleResult.UNFINISHED
            assert term.screen.get_cursor_line() == "Name:"
            assert (await term.run(b"me"))[0] is SettleResult.FINISHED


@pytest.mark.skipif(shutil.which("dash") is None, reason="needs dash")
async def test_shell_without_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _program(monkeypatch, "dash", "-i") as term:
        result, seconds = await term.run(b"sleep 0.6")
        assert term.screen.shell_state is ShellState.INIT
        assert result is SettleResult.SETTLED
        assert seconds >= 0.6
