from __future__ import annotations

import fcntl
import os
import pty
import struct
import termios
import tty
from collections.abc import Iterator

import pyte
import pytest

from expecto.style import (
    Colors,
    Mark,
    fresh_line,
    parse_color,
    set_colors,
    sgr,
    show,
    spinner,
    terminal_columns,
)


@pytest.fixture(autouse=True)
def restore_default_colors() -> Iterator[None]:
    yield
    set_colors(Colors())


class TestParseColor:
    @pytest.mark.parametrize(("value", "expected"), [
        ("#ffcc00", "38;2;255;204;0"), ("#FFCC00", "38;2;255;204;0"),
        ("black", "30"), ("red", "31"), ("white", "37"),
        ("bright-black", "90"), ("bright-red", "91"), ("bright-white", "97"),
    ])
    def test_becomes_sgr(self, value: str, expected: str) -> None:
        assert parse_color(value) == expected

    @pytest.mark.parametrize("value", [
        "", "36", "1;90", "ffffff", "#fff", "#gggggg", "#ffffff00", "#red",
        "\x1b[36m", "gray", "Red", "bright-", "bright-bright-red", "bright-#ffffff",
    ])
    def test_rejects_anything_else(self, value: str) -> None:
        with pytest.raises(ValueError, match="expected"):
            parse_color(value)


def test_each_kind_of_text_has_its_color() -> None:
    def shown() -> list[str]:
        roles = ("text", "query", "slash_command", "code")
        levels = ("mutating", "unknown", "destructive")
        marks = (Mark.ACTION, Mark.NOTICE, Mark.PROBLEM, Mark.RISK)
        return [*map(sgr, (*roles, *(mark.role for mark in marks), *levels))]

    names = (
        "bright-black", "blue", "cyan", "cyan", "yellow", "green", "red",
        "red", "yellow", "magenta", "red",
    )
    assert shown() == [f"\x1b[{parse_color(name)}m" for name in names]
    set_colors(Colors(*map(str, range(1, 12))))
    assert shown() == [f"\x1b[{n}m" for n in range(1, 12)]


class TestShow:
    @pytest.fixture
    def fds(self) -> Iterator[tuple[int, int]]:
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 5, 20, 0, 0))
        tty.setraw(slave)
        yield master, slave
        os.close(master)
        os.close(slave)

    def test_marks_each_line(self, fds: tuple[int, int]) -> None:
        master, slave = fds
        show(slave, Mark.PROBLEM, "one\ntwo", end="\r\n")
        assert os.read(master, 4096) == b"\r\n\x1b[31m! one\r\n\x1b[31m! two\x1b[0m\r\n"

    def test_only_the_mark_of_a_notice_is_colored(self, fds: tuple[int, int]) -> None:
        master, slave = fds
        show(slave, Mark.NOTICE, "one\ntwo")
        assert os.read(master, 4096).decode() == (
            "\r\n\x1b[32m● \x1b[90mone\r\n\x1b[32m● \x1b[90mtwo\x1b[0m"
        )

    @pytest.mark.parametrize(
        ("before", "row"),
        [("", 0), ("x\r\n", 1), ("x", 1), ("x" * 19, 1), ("x" * 20, 1), ("あ" * 10, 1)],
    )
    def test_fresh_line(self, fds: tuple[int, int], before: str, row: int) -> None:
        master, slave = fds
        assert terminal_columns(slave) == 20
        show(slave, Mark.NOTICE, "done", start=fresh_line(slave))
        screen = pyte.Screen(20, 5)
        pyte.Stream(screen).feed(before + os.read(master, 4096).decode())
        assert screen.display[row].rstrip() == "● done"
        assert not "".join(screen.display[row + 1 :]).strip()

class TestSpinner:
    async def test_erases_only_its_own_cell(self) -> None:
        read_fd, write_fd = os.pipe()
        async with spinner(write_fd):
            pass
        os.close(write_fd)
        with open(read_fd, "rb") as f:
            output = f.read().decode()
        screen = pyte.Screen(20, 3)
        pyte.Stream(screen).feed("\x1b[2;1Hline 2\r\nline 3\x1b[1;1H" + output)
        assert [row.rstrip() for row in screen.display] == ["", "line 2", "line 3"]
