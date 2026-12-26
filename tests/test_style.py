from __future__ import annotations

from collections.abc import Iterator

import pytest

from expecto import style
from expecto.style import (
    DEFAULT_COLOR,
    DEFAULT_SLASH_COMMAND_COLOR,
    parse_color,
    query_sgr,
    set_color,
    set_query_color,
    set_slash_command_color,
    sgr,
    slash_command_sgr,
)


@pytest.fixture(autouse=True)
def restore_default_color() -> Iterator[None]:
    yield
    set_color(DEFAULT_COLOR)
    set_query_color(None)
    set_slash_command_color(DEFAULT_SLASH_COMMAND_COLOR)


class TestParseColor:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [("#ffffff", "38;2;255;255;255"), ("#1A2b3c", "38;2;26;43;60")],
    )
    def test_converts_rgb_to_sgr(self, value: str, expected: str) -> None:
        assert parse_color(value) == expected

    @pytest.mark.parametrize(
        "value",
        ["", "cyan", "36", "1;90", "ffffff", "#fff", "#gggggg", "#ffffff00", "\x1b[36m"],
    )
    def test_rejects_anything_else(self, value: str) -> None:
        with pytest.raises(ValueError):
            parse_color(value)


class TestSetColor:
    def test_default_is_gray(self) -> None:
        assert sgr() == "\x1b[90m"

    def test_set_color_changes_sgr(self) -> None:
        set_color("1;36")
        assert sgr() == "\x1b[1;36m"
        assert style.sgr() == "\x1b[1;36m"  # read at call time, not import time


class TestSetQueryColor:
    def test_unset_follows_color(self) -> None:
        assert query_sgr() == "\x1b[90m"
        set_color("1;36")
        assert query_sgr() == "\x1b[1;36m"

    def test_set_query_color_is_independent(self) -> None:
        set_query_color("33")
        set_color("1;36")
        assert query_sgr() == "\x1b[33m"
        assert sgr() == "\x1b[1;36m"

    def test_none_restores_following_color(self) -> None:
        set_query_color("33")
        set_query_color(None)
        assert query_sgr() == sgr()


def test_slash_command_color_is_independent() -> None:
    set_color("1;36")
    set_query_color("33")
    assert slash_command_sgr() == "\x1b[36m"
    set_slash_command_color("35")
    assert slash_command_sgr() == "\x1b[35m"
