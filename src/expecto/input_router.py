from __future__ import annotations

import contextlib
import enum
import re
from collections.abc import Callable

from expecto.response_filter import FilterResult, ResponseFilter

# A Ctrl key or Esc under xterm's modifyOtherKeys or the kitty keyboard
# protocol: Ctrl-/ is "CSI 27 ; 5 ; 47 ~" or "CSI 47 ; 5 u" instead of 0x1F
# (docs/Terminal.md, "Keys").
_MODIFIED_KEY = re.compile(
    rb"\x1b\["
    rb"(?:27;(?P<xmod>\d+)(?::\d+)*;(?P<xcode>\d+)~"          # modifyOtherKeys
    rb"|(?P<ucode>\d+)(?::\d+)*(?:;(?P<umod>\d+)(?::\d+)*(?:;[\d:]*)?)?u)"  # CSI u
)

# Modifier bits, once the encoding's +1 bias is removed:
# 1 = Shift, 2 = Alt, 4 = Ctrl, 8 = Super, 64 = Caps Lock, 128 = Num Lock.
_MOD_SHIFT = 0x01
_MOD_CTRL = 0x04
_MOD_LOCKS = 0x40 | 0x80

_ESC = 0x1B

# The keys that yield the control bytes other than Ctrl+letter.
_CTRL_BASE_CODES: dict[int, tuple[int, ...]] = {
    0x00: (0x40, 0x20),        # @ Space
    0x1B: (0x5B,),             # [
    0x1C: (0x5C,),             # backslash
    0x1D: (0x5D,),             # ]
    0x1E: (0x5E, 0x36),        # ^ 6
    0x1F: (0x5F, 0x2F, 0x37),  # _ / 7
}


def _base_codes(control_byte: int) -> tuple[int, ...]:
    """The codes of the keys that produce this control byte with Ctrl."""
    if 0x01 <= control_byte <= 0x1A:
        lower = control_byte + 0x60
        return (lower, lower - 0x20)  # a-z, and A-Z when Shift is held too
    return _CTRL_BASE_CODES.get(control_byte, ())


def rewrite_modified_keys(data: bytes, wanted: frozenset[int]) -> bytes:
    """Turn CSI-encoded Ctrl keys and Esc back into their legacy control
    byte, for the bytes in `wanted` only. Everything else is returned byte
    for byte."""
    def replace(match: re.Match[bytes]) -> bytes:
        code = int(match["xcode"] or match["ucode"])
        modifier = int(match["xmod"] or match["umod"] or 1)
        held = max(modifier - 1, 0) & ~_MOD_LOCKS
        if code == _ESC and _ESC in wanted and not held:
            return b"\x1b"
        # Ctrl, possibly with Shift: the keyboard layout decides which of
        # "/" and "_" needs it.
        if held & ~_MOD_SHIFT == _MOD_CTRL:
            for control_byte in wanted:
                if code in _base_codes(control_byte):
                    return bytes([control_byte])
        return match[0]

    return _MODIFIED_KEY.sub(replace, data)


class State(enum.Enum):
    PASSTHROUGH = "passthrough"
    QUERY = "query"
    EXECUTING = "executing"


class QueryKey(enum.Enum):
    """An editing key of the query line."""

    LEFT = "left"
    RIGHT = "right"
    HOME = "home"
    END = "end"
    DELETE = "delete"


# A key that is one CSI ("ESC [", parameters, final byte) or SS3 ("ESC O",
# final byte) sequence.
_KEY_SEQUENCE = re.compile(rb"\x1b(?:O|\[(?P<params>[ -?]*))(?P<final>[@-~])")

# The cursor keys by final byte, and the "CSI <n> ~" keys by their first
# parameter. Home and End have two numberings (vt220: 1 / 4, rxvt: 7 / 8).
# Other parameters are ignored: a modified arrow moves like the plain one.
_FINAL_BYTE_KEYS: dict[bytes, QueryKey] = {
    b"D": QueryKey.LEFT,
    b"C": QueryKey.RIGHT,
    b"H": QueryKey.HOME,
    b"F": QueryKey.END,
}
_TILDE_KEYS: dict[bytes, QueryKey] = {
    b"1": QueryKey.HOME,
    b"7": QueryKey.HOME,
    b"4": QueryKey.END,
    b"8": QueryKey.END,
    b"3": QueryKey.DELETE,
}

# Emacs-style control keys: Ctrl-A, Ctrl-E, Ctrl-B, Ctrl-F.
_CTRL_KEYS: dict[int, QueryKey] = {
    0x01: QueryKey.HOME,
    0x05: QueryKey.END,
    0x02: QueryKey.LEFT,
    0x06: QueryKey.RIGHT,
}


class InputRouter:
    def __init__(
        self,
        write_to_pty: Callable[[bytes], None],
        on_query_submit: Callable[[str], None],
        on_query_cancel: Callable[[], None],
        on_query_start: Callable[[], None] = lambda: None,
        on_query_update: Callable[[str, int], None] = lambda text, cursor: None,
        hotkey: int = 0x1F,
    ) -> None:
        self._write_to_pty = write_to_pty
        self._on_query_submit = on_query_submit
        self._on_query_cancel = on_query_cancel
        self._on_query_start = on_query_start
        self._on_query_update = on_query_update
        self._hotkey = hotkey
        self.state: State = State.PASSTHROUGH
        self.query_text: str = ""
        # Where in query_text the next character goes.
        self.query_cursor: int = 0
        self._utf8_pending: bytearray = bytearray()
        self._on_executing_input: Callable[[bytes], None] = lambda data: None
        # Bytes of the current chunk for that handler.
        self._executing_input: bytearray = bytearray()
        self._response_filter: ResponseFilter = ResponseFilter()

    def set_executing_input_handler(self, handler: Callable[[bytes], None]) -> None:
        """Set the receiver for input typed while an execution is running,
        one call per chunk."""
        self._on_executing_input = handler

    def set_passthrough(self) -> None:
        """Return to passthrough (called when an execution finishes)."""
        self.state = State.PASSTHROUGH
        self._clear_query()
        # The remainder of a split terminal reply flows to the pty
        # directly from here on; forward what was already buffered.
        pending = self._response_filter.take_pending()
        if pending:
            self._write_to_pty(pending)

    def handle(self, data: bytes) -> None:
        # Decided once per chunk, from the state the chunk arrives in;
        # one key press is one chunk, so this does not straddle a
        # transition in practice.
        data = rewrite_modified_keys(data, self._claimed_keys())
        for byte in data:
            self._handle_byte(byte)
        if self.state != State.PASSTHROUGH:
            for byte in self._response_filter.flush_chunk_end():
                self._dispatch_byte(byte)
        if self._executing_input:
            typed = bytes(self._executing_input)
            self._executing_input.clear()
            self._on_executing_input(typed)

    def _claimed_keys(self) -> frozenset[int]:
        """The keys whose CSI-encoded form is decoded back to a control
        byte (docs/Terminal.md, "Keys")."""
        if self.state == State.PASSTHROUGH:
            return frozenset({self._hotkey})
        editing = _CTRL_KEYS if self.state == State.QUERY else ()
        return frozenset({self._hotkey, 0x03, _ESC, *editing})

    def _handle_byte(self, byte: int) -> None:
        if self.state == State.PASSTHROUGH:
            self._dispatch_byte(byte)
            return
        # The terminal's replies to the child must reach it even while
        # input is withheld from it (docs/Terminal.md, "Replies from the terminal").
        result, seq = self._response_filter.feed(byte)
        if result == FilterResult.PASS:
            self._dispatch_byte(byte)
        elif result == FilterResult.RESPONSE:
            self._write_to_pty(seq)
        elif result == FilterResult.REJECT:
            key = _KEY_SEQUENCE.fullmatch(seq)
            if self.state == State.QUERY and key is not None:
                # One with no meaning in the query line (Up, F1, ...) is
                # dropped: replaying its bytes would read the leading ESC as
                # the Esc key and leak the rest to the child.
                if key["final"] == b"~":
                    edit = _TILDE_KEYS.get((key["params"] or b"").split(b";")[0])
                else:
                    edit = _FINAL_BYTE_KEYS.get(key["final"])
                if edit is not None:
                    self._edit_query(edit)
                return
            for buffered in seq:
                self._dispatch_byte(buffered)

    def _dispatch_byte(self, byte: int) -> None:
        if self.state == State.EXECUTING:
            self._executing_input.append(byte)
        elif self.state == State.QUERY:
            self._handle_query(byte)
        elif byte == self._hotkey:
            self.state = State.QUERY
            self._clear_query()
            self._on_query_start()
        else:
            self._write_to_pty(bytes([byte]))

    def _handle_query(self, byte: int) -> None:
        if pending := self._utf8_pending:
            if 0x80 <= byte <= 0xBF:
                pending.append(byte)
                if len(pending) >= 2 + (pending[0] >= 0xE0) + (pending[0] >= 0xF0):
                    with contextlib.suppress(UnicodeDecodeError):
                        self._insert_query_char(pending.decode())
                    pending.clear()
                return
            pending.clear()

        if byte == 0x0D:  # Enter
            # The submit callback starts the execution task; input stays
            # routed to the executing handler until the task's done
            # callback calls set_passthrough().
            self.state = State.EXECUTING
            self._on_query_submit(self.query_text)
        elif byte in (_ESC, 0x03):  # Esc, Ctrl-C
            self.state = State.PASSTHROUGH
            self._clear_query()
            self._on_query_cancel()
        elif byte == 0x7F:  # Backspace
            if self.query_cursor > 0:
                self.query_cursor -= 1
                self._edit_query(QueryKey.DELETE)
        elif byte in _CTRL_KEYS and byte != self._hotkey:
            self._edit_query(_CTRL_KEYS[byte])
        elif byte >= 0xC0:  # Start of multi-byte UTF-8
            self._utf8_pending.append(byte)
        elif byte >= 0x20:  # printable ASCII
            self._insert_query_char(chr(byte))

    def _insert_query_char(self, char: str) -> None:
        cursor = self.query_cursor
        self.query_text = self.query_text[:cursor] + char + self.query_text[cursor:]
        self.query_cursor += 1
        self._on_query_update(self.query_text, self.query_cursor)

    def _edit_query(self, key: QueryKey) -> None:
        """Apply a cursor-movement or deletion key to the query line."""
        text, cursor = self.query_text, self.query_cursor
        if key == QueryKey.DELETE:
            text = text[:cursor] + text[cursor + 1:]
        else:
            cursor = {
                QueryKey.LEFT: max(cursor - 1, 0),
                QueryKey.RIGHT: min(cursor + 1, len(text)),
                QueryKey.HOME: 0,
                QueryKey.END: len(text),
            }[key]
        if (text, cursor) != (self.query_text, self.query_cursor):
            self.query_text, self.query_cursor = text, cursor
            self._on_query_update(text, cursor)

    def _clear_query(self) -> None:
        self.query_text = ""
        self.query_cursor = 0
        self._utf8_pending.clear()
