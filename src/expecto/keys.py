from __future__ import annotations

import re

# What each named key sends: the byte sequence a terminal emits for that
# key in normal (non-application) mode. Names are matched
# case-insensitively; <lt> is a literal "<".
_NAMED_KEYS: dict[str, bytes] = {
    "esc": b"\x1b",
    "cr": b"\r",
    "enter": b"\r",
    "tab": b"\t",
    "bs": b"\x7f",
    "space": b" ",
    "lt": b"<",
    "up": b"\x1b[A",
    "down": b"\x1b[B",
    "right": b"\x1b[C",
    "left": b"\x1b[D",
    "home": b"\x1b[H",
    "end": b"\x1b[F",
    "pgup": b"\x1b[5~",
    "pgdn": b"\x1b[6~",
    "del": b"\x1b[3~",
    "insert": b"\x1b[2~",
    "f1": b"\x1bOP",
    "f2": b"\x1bOQ",
    "f3": b"\x1bOR",
    "f4": b"\x1bOS",
    "f5": b"\x1b[15~",
    "f6": b"\x1b[17~",
    "f7": b"\x1b[18~",
    "f8": b"\x1b[19~",
    "f9": b"\x1b[20~",
    "f10": b"\x1b[21~",
    "f11": b"\x1b[23~",
    "f12": b"\x1b[24~",
}

# Keys that only move the cursor or scroll, in any program.
MOVEMENT_KEYS: frozenset[bytes] = frozenset(
    _NAMED_KEYS[name]
    for name in ("up", "down", "right", "left", "home", "end", "pgup", "pgdn")
)

# <C-x> for the control characters.
_CTRL_KEYS = "abcdefghijklmnopqrstuvwxyz@[\\]^_"

# A line break, a token (group 1), or a plain character.
_KEY = re.compile(r"\r?\n|<([^>]*)>|.", re.DOTALL)


def parse_key_units(spec: str) -> list[bytes]:
    """Turn a key spec into the bytes a terminal would send, one item per
    key, so that typing the items one by one never splits a key.

    Plain characters are typed as-is (UTF-8); angle-bracket tokens name
    special keys: <CR>, <Up>, <F5>, control characters as <C-x>, and <lt>
    for a literal "<". A line break ("\\n" or "\\r\\n") is typed as Enter
    (docs/Execution.md §2); <C-j> still sends a real LF.

    Raises ValueError (naming the offending token) for an unknown key or
    an unclosed "<"."""
    units: list[bytes] = []
    for match in _KEY.finditer(spec):
        if match[1] is not None:
            units.append(_key_bytes(match[1]))
        elif match[0] == "<":
            raise ValueError(
                f"unclosed '<' at position {match.start()}; "
                "use <lt> to type a literal '<'",
            )
        else:
            units.append(b"\r" if "\n" in match[0] else match[0].encode())
    return units


def _key_bytes(token: str) -> bytes:
    lowered = token.lower()
    if lowered in _NAMED_KEYS:
        return _NAMED_KEYS[lowered]
    if lowered.startswith("c-") and len(token) == 3:
        char = lowered[2]
        if char in _CTRL_KEYS:
            return bytes([ord(char) & 0x1F])
        if char == "?":
            return b"\x7f"
    raise ValueError(
        f"unknown key <{token}>; use <lt> to type a literal '<'. Known keys: "
        "<C-x>, " + ", ".join(f"<{name}>" for name in _NAMED_KEYS),
    )
