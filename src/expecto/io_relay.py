from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from typing import IO, TYPE_CHECKING

from expecto.fdio import write_all
from expecto.style import Mark, fresh_line, one_line, show

if TYPE_CHECKING:
    from collections.abc import Coroutine, Iterator

    from expecto.input_router import InputRouter
    from expecto.screen_buffer import ScreenBuffer


# The most characters shown of the error that ended an execution.
_ERROR_MAX_CHARS = 400


class IORelay:
    """The single always-on relay pump plus the event hub for executions
    (docs/Design.md, "Concurrency")."""

    def __init__(
        self,
        input_router: InputRouter,
        screen_buffer: ScreenBuffer,
        log_file: IO[str] | None = None,
    ) -> None:
        self._input_router = input_router
        self._screen_buffer = screen_buffer
        self._log_file = log_file

        self._pty_fd: int = -1
        self._stdin_fd: int = -1
        self._stdout_fd: int = -1
        self._closed: asyncio.Event = asyncio.Event()
        # Set on every chunk of pty output; expecto.settle clears it.
        self.output_seen: asyncio.Event = asyncio.Event()
        self._sgr_reset_armed: bool = False
        self._exec_task: asyncio.Task[None] | None = None
        self._key_request: asyncio.Future[bytes] | None = None

        input_router.set_executing_input_handler(self._on_executing_input)

    async def run(
        self,
        pty_master_fd: int,
        stdin_fd: int | None = None,
        stdout_fd: int | None = None,
    ) -> None:
        self._pty_fd = pty_master_fd
        self._stdin_fd = stdin_fd if stdin_fd is not None else sys.stdin.fileno()
        self._stdout_fd = stdout_fd if stdout_fd is not None else sys.stdout.fileno()

        loop = asyncio.get_running_loop()
        loop.add_reader(self._stdin_fd, self._on_stdin)
        loop.add_reader(self._pty_fd, self._on_pty)
        try:
            await self._closed.wait()
        finally:
            self._remove_readers()
            if self._exec_task is not None:
                self._exec_task.cancel()
                # Let the execution task's cleanup (finally blocks) run.
                await asyncio.gather(self._exec_task, return_exceptions=True)

    # --- pty output control (used by Executor) ---

    @contextlib.contextmanager
    def pty_held(self) -> Iterator[None]:
        """Leave pty output in the kernel buffer during the block, so that
        it does not mix with what expecto draws (docs/Terminal.md)."""
        loop = asyncio.get_running_loop()
        held = self._pty_fd >= 0 and loop.remove_reader(self._pty_fd)
        try:
            yield
        finally:
            if held and not self._closed.is_set():
                loop.add_reader(self._pty_fd, self._on_pty)

    def arm_sgr_reset_at_newline(self) -> None:
        """The caller has switched the outer tty color before injecting a
        command; emit an SGR reset right after the next relayed newline
        (the echoed Enter, ending the echoed command line)."""
        self._sgr_reset_armed = True

    def flush_sgr_reset(self) -> None:
        """Emit the pending SGR reset now (no newline arrived before
        settle / interrupt / EOF). Idempotent."""
        if self._sgr_reset_armed:
            self._sgr_reset_armed = False
            write_all(self._stdout_fd, b"\x1b[0m")

    # --- input while an execution is running (used by Executor) ---

    async def next_key(self) -> bytes:
        """Wait for the next input other than Ctrl-C, as the bytes of one
        read: a key press, or a longer sequence such as an arrow key, a
        mouse report, or pasted text. Comparing it as a whole keeps a "y"
        inside such a sequence from passing for the key."""
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._key_request = fut
        try:
            return await fut
        finally:
            self._key_request = None

    def _on_executing_input(self, data: bytes) -> None:
        if 0x03 in data:
            if self._exec_task is not None:
                self._exec_task.cancel()
        elif self._key_request is not None and not self._key_request.done():
            self._key_request.set_result(data)
        # Other keys typed while an execution is running are discarded.

    # --- execution task management ---

    def start_execution(self, coro: Coroutine[object, object, None]) -> asyncio.Task[None]:
        """Run an execution as the current execution task."""
        task = asyncio.get_running_loop().create_task(coro)
        self._exec_task = task
        task.add_done_callback(self._on_execution_done)
        return task

    def _on_execution_done(self, task: asyncio.Task[None]) -> None:
        self._exec_task = None
        self.flush_sgr_reset()
        self._input_router.set_passthrough()
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            show(
                self._stdout_fd, Mark.PROBLEM,
                f"Error: {type(exc).__name__}: {one_line(str(exc), _ERROR_MAX_CHARS)}",
                start=fresh_line(self._stdout_fd), end="\r\n",
            )

    # --- fd callbacks ---

    def _read(self, fd: int) -> bytes:
        """The next chunk, empty at the end of the input."""
        try:
            data = os.read(fd, 4096)
        except OSError:
            data = b""
        if not data:
            self.stop()
        return data

    def _on_stdin(self) -> None:
        if not (data := self._read(self._stdin_fd)):
            return
        if self._log_file is not None:
            self._log_file.write(f"stdin: {data!r}\n")
            self._log_file.flush()
        self._input_router.handle(data)

    def _on_pty(self) -> None:
        if not (data := self._read(self._pty_fd)):
            return
        self._screen_buffer.feed(data)
        if self._sgr_reset_armed and (end := data.find(b"\n") + 1):
            self._sgr_reset_armed = False
            data = data[:end] + b"\x1b[0m" + data[end:]
        write_all(self._stdout_fd, data)
        self.output_seen.set()

    # --- shutdown ---

    def stop(self) -> None:
        if not self._closed.is_set():
            self._remove_readers()
            self._closed.set()

    def _remove_readers(self) -> None:
        loop = asyncio.get_running_loop()
        loop.remove_reader(self._stdin_fd)
        loop.remove_reader(self._pty_fd)
