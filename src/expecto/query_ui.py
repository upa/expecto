from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING

from expecto.fdio import write_all
from expecto.slash_commands import is_slash_command
from expecto.style import sgr, terminal_columns

if TYPE_CHECKING:
    from collections.abc import Callable


def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1 for ch in text)


_PROMPT = "? "


def _colored(text: str, shown: str) -> str:
    """shown, which is part of the query text, in the color of the text."""
    role = "slash_command" if is_slash_command(text) else "query"
    return f"{sgr(role)}{shown}\x1b[0m"


class QueryModeUI:
    """The "? " miniprompt, drawn inline at the cursor.

    The cursor can sit anywhere in the query text. Moving it right
    re-echoes the characters it passes, which leaves the terminal exactly
    as the original echo did (a pending wrap at the right margin, a wide
    character wrapped early); moving it left positions it by arithmetic
    from the prompt start, relative to the row the cursor is on."""

    def __init__(self, stdout_fd: int, get_cursor_col: Callable[[], int]) -> None:
        self._stdout_fd = stdout_fd
        self._get_cursor_col = get_cursor_col
        self._visible: bool = False
        self._start_col: int = 0
        self._text: str = ""
        # The terminal cursor: before character _cursor of _text, on the
        # row _row lines below the prompt's first row.
        self._cursor: int = 0
        self._row: int = 0

    def show(self) -> None:
        self._visible = True
        self._start_col = self._get_cursor_col()
        self._text = ""
        self._cursor = 0
        self._write(_colored("", _PROMPT))
        self._row = self._row_after_write(0)

    def update(self, text: str, cursor: int) -> None:
        """Show text as the query, with the cursor before character
        `cursor` of it."""
        if not self._visible:
            return
        old, self._text = self._text, text
        typed_at_end = (
            self._cursor == len(old) and cursor == len(text) and text.startswith(old)
        )
        if text != old and not typed_at_end:
            self._erase()
            self._write(_colored("", _PROMPT) + _colored(text, text))
            self._cursor = len(text)
            self._row = self._row_after_write(len(text))
        self._move_cursor(cursor)

    def hide(self) -> None:
        if self._visible:
            self._visible = False
            self._erase()

    def finalize(self) -> None:
        """Keep the query text on screen and mark the prompt invisible.

        A trailing space closes it, so that the spinner does not run
        straight on from it. No newline is written (docs/Terminal.md, "Query line")."""
        if not self._visible:
            return
        self._move_cursor(len(self._text))
        self._visible = False
        self._write(" ")

    def _move_cursor(self, cursor: int) -> None:
        """Move the terminal cursor before character `cursor` of the
        query text."""
        if cursor > self._cursor:
            passed = self._text[self._cursor:cursor]
            self._write(_colored(self._text, passed))
            self._row = self._row_after_write(cursor)
        elif cursor < self._cursor:
            # A character sits at the target, so it is never in the
            # pending-wrap state the end of a full row would be.
            cols = terminal_columns(self._stdout_fd)
            offset = self._offset(cursor)
            self._move_to(offset // cols, offset % cols)
        self._cursor = cursor

    def _erase(self) -> None:
        self._move_to(0, self._start_col)
        self._write("\x1b[J")

    def _move_to(self, row: int, col: int) -> None:
        """Move to (row, col), row counted from the prompt's first row."""
        self._write("\r")
        if self._row != row:
            self._write(f"\x1b[{abs(self._row - row)}{'A' if self._row > row else 'B'}")
        if col > 0:
            self._write(f"\x1b[{col}C")
        self._row = row

    def _offset(self, cursor: int) -> int:
        """Columns from the start of the prompt's first row to just
        before character `cursor` of the query text."""
        return self._start_col + display_width(_PROMPT + self._text[:cursor])

    def _row_after_write(self, cursor: int) -> int:
        """The row the cursor is on once the text up to `cursor` has been
        written. Writing that ends exactly at the right margin leaves the
        cursor on the same row (deferred wrap), not the next."""
        return (self._offset(cursor) - 1) // terminal_columns(self._stdout_fd)

    def _write(self, text: str) -> None:
        write_all(self._stdout_fd, text.encode())
