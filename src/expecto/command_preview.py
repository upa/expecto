from __future__ import annotations

import os
import unicodedata

from expecto.fdio import write_all
from expecto.query_ui import display_width
from expecto.style import sgr

_MARKER = "▸ "
_INDENT = "  "


def visible_text(text: str) -> str:
    """Spell out characters that show nothing or reorder the text around
    them, so that the user sees what will be typed."""
    return "".join(
        f"\\u{ord(ch):04x}" if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp")
        else ch
        for ch in text
    )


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


class CommandPreview:
    """Commands awaiting the user's decision, listed below the cursor's
    line with a footer. The list stays on the screen; only the footer's
    last line changes while the user decides."""

    def __init__(self, stdout_fd: int, commands: list[str]) -> None:
        self._stdout_fd = stdout_fd
        self._lines: list[str] = []
        for command in commands:
            first, *rest = command.split("\n")
            self._lines.append(_MARKER + visible_text(first))
            self._lines.extend(_INDENT + visible_text(line) for line in rest)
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
