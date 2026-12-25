from __future__ import annotations

import os


class ApprovalStore:
    """Commands the user has allowed for the session or permanently.

    The file is read only here, at startup, so that a command that writes
    to it approves nothing within the session."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._stored: set[str] = set()
        try:
            with open(path, encoding="utf-8") as f:
                self._stored = {line.rstrip("\n") for line in f} - {""}
        except (OSError, UnicodeDecodeError):
            pass
        self._allowed: set[str] = set(self._stored)

    def allows(self, command: str) -> bool:
        return command in self._allowed

    def allow_for_session(self, command: str) -> None:
        self._allowed.add(command)

    def allow_permanently(self, command: str) -> None:
        """Raises OSError when the file cannot be written; the command is
        then allowed for the session only."""
        self._allowed.add(command)
        if command in self._stored:
            return
        os.makedirs(os.path.dirname(self._path) or ".", mode=0o700, exist_ok=True)
        fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with open(fd, "a", encoding="utf-8") as f:
            os.fchmod(fd, 0o600)
            f.write(command + "\n")
        self._stored.add(command)
