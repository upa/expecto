from __future__ import annotations

import atexit
import os
import sys
import termios
import tty


class TTYController:
    def __init__(self) -> None:
        self._fd: int = sys.stdin.fileno()
        self._is_tty: bool = os.isatty(self._fd)
        self._original_termios: list[int | list[bytes | int]] | None = None

    def enter_raw(self) -> None:
        if not self._is_tty:
            return
        self._original_termios = termios.tcgetattr(self._fd)
        tty.setraw(self._fd)
        atexit.register(self.restore)

    def restore(self) -> None:
        if self._original_termios is not None:
            termios.tcsetattr(self._fd, termios.TCSAFLUSH, self._original_termios)
            self._original_termios = None

    def get_window_size(self) -> tuple[int, int]:
        return termios.tcgetwinsize(self._fd) if self._is_tty else (24, 80)
