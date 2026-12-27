from __future__ import annotations

import os


def write_all(fd: int, data: bytes) -> None:
    """Write every byte of data to fd. os.write() may consume only a part:
    a write to the pty master stops when the child's tty input buffer is
    full, and a signal may arrive after some bytes were transferred."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            # Cannot happen for a non-empty buffer; refuse to spin if it does.
            raise OSError(f"write to fd {fd} made no progress")
        view = view[written:]
