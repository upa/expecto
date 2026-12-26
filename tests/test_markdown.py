from __future__ import annotations

import pytest

from expecto.markdown import MarkdownRenderer


_BOLD = "\x1b[1m"


def _bold(text: str) -> str:
    return f"{_BOLD}{text}\x1b[22m"


def _code(text: str) -> str:
    return f"\x1b[36m{text}\x1b[90m"


@pytest.mark.parametrize(("text", "shown"), [
    ("**重要**です", f"{_bold('重要')}です"),
    ("**a b** c **d**", f"{_bold('a b')} c {_bold('d')}"),
    ("- **a**: 1\n- **b**: 2", f"- {_bold('a')}: 1\n- {_bold('b')}: 2"),
    ("**a ** b**", _bold("a ** b")),
    ("***a***", _bold("*a*")),
    ("`ls -l`と`$ `", f"{_code('ls -l')}と{_code('$ ')}"),
    ("`a/**/b/**`", _code("a/**/b/**")),
    ("**run `ls **` now**", _bold(f"run {_code('ls **')} now")),
    ("```sh\n`a` **a**\n```\n**b**", f"```sh\n`a` **a**\n```\n{_bold('b')}"),
    ("a ` b\n**c**", f"a ` b\n{_bold('c')}"),
    ("# 結果\nok\n### b c", f"{_bold('# 結果')}\nok\n{_bold('### b c')}"),
    ("## a **b** `c/**/d/**` e", _bold(f"## a {_BOLD}b {_code('c/**/d/**')} e")),
    ("## **a**\n\nb", f"{_bold(f'## {_BOLD}a')}\n\nb"),
    ("```\n# a\n```\n# b", f"```\n# a\n```\n{_bold('# b')}"),
])
def test_pairs_are_rendered(text: str, shown: str) -> None:
    _check(text, shown)


@pytest.mark.parametrize("text", [
    "plain * text *",
    "src/**/*.py is\nfine",
    "2 ** 3 ** 4",
    "** a b **",
    "**a\nb**",
    "`a\nb`",
    "``a ` b``",
    "****",
    "*******",
    "**",
    "`",
    "a*",
    "a **b",
    "a `b",
    "a # b ## c",
    "**x # y",
    "#1 and #2",
    "#!/bin/sh",
    "####### a",
    "#",
    "# \na",
    " # a",
])
def test_anything_else_is_shown_as_it_is(text: str) -> None:
    _check(text, text)


def _check(text: str, shown: str) -> None:
    for size in (len(text), 1, 2, 3):
        renderer = MarkdownRenderer()
        chunks = [text[i:i + size] for i in range(0, len(text), size)]
        assert "".join(map(renderer.feed, chunks)) + renderer.flush() == shown


def test_only_an_open_pair_is_held_back() -> None:
    renderer = MarkdownRenderer()
    assert renderer.feed("see *") == "see "
    assert renderer.feed("*a") == ""
    assert renderer.feed(" b**") == ""
    assert renderer.feed(" and `l") == f"{_bold('a b')} and "
    assert renderer.feed("s`.") == f"{_code('ls')}."
    assert renderer.feed("**x/y\nnext") == "**x/y\nnext"
    assert renderer.feed(" 2 ** 3") == " 2 ** 3"
