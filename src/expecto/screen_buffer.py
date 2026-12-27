from __future__ import annotations

import codecs
from collections import deque
from dataclasses import dataclass

import pyte
import pyte.modes
from pyte.screens import Char, StaticDefaultDict

from expecto.response_filter import FilterResult, ResponseFilter
from expecto.settle import ShellState

_BRACKETED_PASTE = 2004
_ALTERNATE_SCREENS = frozenset({47, 1047, 1049})


class _CountingDeque(deque[StaticDefaultDict[int, Char]]):
    """Deque that counts total appends. The count is monotonic: it survives
    maxlen evictions and clear(), so it serves as an absolute line counter
    for lines pushed into scrollback."""

    total_appended: int = 0

    def append(self, x: StaticDefaultDict[int, Char]) -> None:
        super().append(x)
        self.total_appended += 1


class _Screen(pyte.HistoryScreen):
    """HistoryScreen that also tracks the modes pyte has no notion of."""

    shell_state: ShellState = ShellState.INIT
    full_screen: bool = False

    def set_mode(self, *modes: int, **kwargs: bool) -> None:
        super().set_mode(*modes, **kwargs)
        if kwargs.get("private"):
            self._track_modes(modes, on=True)

    def reset_mode(self, *modes: int, **kwargs: bool) -> None:
        super().reset_mode(*modes, **kwargs)
        if kwargs.get("private"):
            self._track_modes(modes, on=False)

    def _track_modes(self, modes: tuple[int, ...], on: bool) -> None:
        if _BRACKETED_PASTE in modes:
            self.shell_state = ShellState.READY if on else ShellState.RUNNING
        if _ALTERNATE_SCREENS.intersection(modes):
            self.full_screen = on

    def reset(self) -> None:
        super().reset()
        self.full_screen = False

    def select_graphic_rendition(self, *attrs: int, private: bool = False) -> None:
        # "CSI ? ... m" asks for a keyboard mode and sets no attribute.
        if not private:
            super().select_graphic_rendition(*attrs)


def _strip_blank_end(lines: list[str]) -> list[str]:
    while lines and lines[-1] == "":
        lines.pop()
    return lines


@dataclass(frozen=True)
class ScreenMark:
    """A point-in-time marker of the screen state, for extracting new output."""

    scrolled_total: int
    cursor_row: int


class ScreenBuffer:
    def __init__(self, rows: int = 24, cols: int = 80, scrollback_lines: int = 5000) -> None:
        self._screen: _Screen = _Screen(cols, rows, history=scrollback_lines)
        self._history_top: _CountingDeque = _CountingDeque(maxlen=scrollback_lines)
        self._screen.history = self._screen.history._replace(top=self._history_top)
        self._stream: pyte.Stream = pyte.Stream(self._screen)
        self._screen.set_mode(pyte.modes.LNM)
        self._decoder: codecs.IncrementalDecoder = (
            codecs.getincrementaldecoder("utf-8")("replace")
        )
        # Whether the child's command line may hold text not yet entered.
        self.input_pending: bool = False
        self._response_filter: ResponseFilter = ResponseFilter()

    def record_input(self, data: bytes) -> None:
        """Note what was sent to the child: only Enter and Ctrl-C are sure
        to leave its command line empty. The terminal's replies to the
        child are not input."""
        for byte in data:
            result, _ = self._response_filter.feed(byte)
            if result in (FilterResult.PASS, FilterResult.REJECT):
                self.input_pending = byte not in b"\r\n\x03"

    def feed(self, data: bytes) -> None:
        """Feed one chunk of raw pty output to the emulator. The decoder
        joins a character that is split across two chunks."""
        try:
            self._stream.feed(self._decoder.decode(data))
        except TypeError:
            self._screen.reset()

    def _render_history_line(self, line: StaticDefaultDict[int, Char]) -> str:
        return "".join(line[col].data for col in sorted(line)).rstrip()

    def _render_screen_row(self, row: int) -> str:
        line = self._screen.buffer[row]
        return "".join(line[col].data for col in range(self._screen.columns)).rstrip()

    def _screen_rows(self) -> list[str]:
        return _strip_blank_end(
            [self._render_screen_row(row) for row in range(self._screen.lines)],
        )

    def get_text(self) -> str:
        history = [self._render_history_line(line) for line in self._history_top]
        return "\n".join(history + self._screen_rows())

    def mark(self) -> ScreenMark:
        """Record the current screen state and reset change tracking.

        Subsequent output can be extracted with get_text_since()."""
        self._screen.dirty.clear()
        return ScreenMark(
            scrolled_total=self._history_top.total_appended,
            cursor_row=self._screen.cursor.y,
        )

    def get_text_since(self, mark: ScreenMark) -> str:
        """Return only the output produced after mark() was taken.

        Combines lines scrolled into history since the mark (excluding
        pre-mark rows that merely scrolled off the screen) with the visible
        rows modified since the mark."""
        scrolled = self._history_top.total_appended - mark.scrolled_total

        # The first lines scrolled off are the pre-mark rows that were above
        # the cursor; skip them. The cursor row itself (command echo) is kept.
        skip = min(scrolled, mark.cursor_row)
        wanted = scrolled - skip
        available = len(self._history_top)
        take = min(wanted, available)
        history_lines = [
            self._render_history_line(line)
            for line in list(self._history_top)[available - take:]
        ]

        dirty = self._screen.dirty
        screen_lines: list[str] = []
        if dirty:
            if scrolled > 0:
                # Scrolling marks every row dirty; start where the mark-time
                # cursor row has moved up to, so stale rows above it are skipped.
                start = max(0, mark.cursor_row - scrolled)
            else:
                start = min(dirty)
            screen_lines = [
                self._render_screen_row(row) for row in range(start, max(dirty) + 1)
            ]

        all_lines = history_lines + _strip_blank_end(screen_lines)
        if wanted > available:
            all_lines.insert(0, "[... earlier output truncated: exceeded scrollback capacity ...]")
        return "\n".join(all_lines)

    def get_visible_text(self) -> str:
        """Render only the currently visible screen (no scrollback),
        with trailing blank lines trimmed. The right view of a
        full-screen application's state."""
        return "\n".join(self._screen_rows())

    def get_cursor(self) -> tuple[int, int]:
        """The cursor position as (row, column), 0-based."""
        return self._screen.cursor.y, self._screen.cursor.x

    def get_cursor_line(self) -> str:
        """The text of the row the cursor is on."""
        return self._render_screen_row(self._screen.cursor.y)

    @property
    def shell_state(self) -> ShellState:
        return self._screen.shell_state

    @shell_state.setter
    def shell_state(self, state: ShellState) -> None:
        self._screen.shell_state = state

    @property
    def full_screen(self) -> bool:
        """Whether a full-screen program, such as an editor, is shown."""
        return self._screen.full_screen

    def get_cursor_col(self) -> int:
        return self._screen.cursor.x

    def resize(self, rows: int, cols: int) -> None:
        self._screen.resize(rows, cols)
