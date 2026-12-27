from __future__ import annotations

import enum

# Safety cap for a pending sequence; anything longer is not a plausible
# terminal response and is handed back to normal input handling.
MAX_SEQUENCE_LEN = 1024


class FilterResult(enum.Enum):
    PASS = "pass"          # byte is not part of an escape sequence
    PENDING = "pending"    # byte absorbed, sequence not yet decided
    RESPONSE = "response"  # a complete terminal response: forward to pty
    REJECT = "reject"      # not a response: replay bytes as normal input


class ResponseFilter:
    """Picks the terminal's replies to the child out of the input, byte by
    byte (docs/Terminal.md, "Replies from the terminal").

    Replies are the CSI sequences that keyboards do not send, and all OSC
    and DCS strings. SS3 sequences ("ESC O" and one byte) are keys, but are
    kept together too, so that they are replayed as a whole."""

    def __init__(self) -> None:
        self._buf: bytearray = bytearray()

    def feed(self, byte: int) -> tuple[FilterResult, bytes]:
        """Process one stdin byte. Returns the verdict and, for RESPONSE
        and REJECT, the buffered sequence the verdict applies to."""
        if not self._buf and byte != 0x1B:
            return FilterResult.PASS, b""
        full = len(self._buf) >= MAX_SEQUENCE_LEN
        self._buf.append(byte)
        result = FilterResult.REJECT if full else self._classify()
        if result == FilterResult.PENDING:
            return result, b""
        return result, self.take_pending()

    def _classify(self) -> FilterResult:
        """The verdict on the buffer, all of which but the last byte is
        known to be the beginning of a sequence."""
        buf, last = self._buf, self._buf[-1]
        if len(buf) == 1:
            return FilterResult.PENDING
        if len(buf) == 2:
            return FilterResult.PENDING if last in b"[]PO" else FilterResult.REJECT
        kind = buf[1:2]
        if kind == b"[":
            if 0x20 <= last <= 0x3F:  # parameter / intermediate bytes
                return FilterResult.PENDING
            # CPR (R), DSR (n), DECRPM ($y), window reports (t); DA (c) and
            # the kitty protocol (u), which keys send without the prefix.
            prefixed = bytes((buf[2], last)) in (b"?c", b">c", b"?u")
            if last in b"Rnyt" or prefixed:
                return FilterResult.RESPONSE
            return FilterResult.REJECT
        if kind == b"O":
            return FilterResult.REJECT
        # OSC or DCS, terminated by ST ("ESC \\"), and OSC also by BEL.
        if buf[-2] == 0x1B:
            return FilterResult.RESPONSE if last == 0x5C else FilterResult.REJECT
        if kind == b"]" and last != 0x1B and last < 0x20:
            return FilterResult.RESPONSE if last == 0x07 else FilterResult.REJECT
        return FilterResult.PENDING

    def flush_chunk_end(self) -> bytes:
        """Called at the end of a stdin read chunk. A lone pending ESC is
        the Esc key, and "ESC O" is Alt-Shift-O, because a key sends its
        whole sequence in one read: both are returned for replay. A longer
        prefix stays pending (a reply split across reads)."""
        return self.take_pending() if self._buf in (b"\x1b", b"\x1bO") else b""

    def take_pending(self) -> bytes:
        """Drain the pending buffer (used when returning to passthrough:
        the remainder of a split reply then flows to the pty directly)."""
        seq = bytes(self._buf)
        self._buf.clear()
        return seq
