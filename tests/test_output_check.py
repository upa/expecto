from __future__ import annotations

import pytest

from expecto.output_check import stop_reason


class TestStopReason:
    @pytest.mark.parametrize("line", [
        "bash: foo: command not found",
        "fish: Unknown command: foo",
        "ls: cannot access 'x': No such file or directory",
        "error: configuration database locked by: root",
        "fatal: not a git repository",
        "% Invalid input detected at '^' marker.",
        "ssh: connect to host r1 port 22: Connection refused",
        "make: *** [Makefile:2: all] Error 1",
        "Traceback (most recent call last):",
    ])
    def test_error_messages(self, line: str) -> None:
        assert stop_reason(f"$ cmd\n{line}\n$", "$") == "error message detected"

    @pytest.mark.parametrize("line", [
        "[sudo] password for upa:",
        "Are you sure you want to continue connecting (yes/no/[fingerprint])?",
        "Do you want to continue? [Y/n]",
        "Proceed with reload? [confirm]",
        " --More-- ",
        "---(more 45%)---",
        "(END)",
        ">",
    ])
    def test_input_prompts(self, line: str) -> None:
        assert stop_reason(f"$ cmd\n{line}", line) == "input prompt detected"

    @pytest.mark.parametrize("line", ["$", "router>", "user@r1> ", "0 errors, 0 warnings"])
    def test_ordinary_output(self, line: str) -> None:
        assert stop_reason(f"$ cmd\nfine\n{line}", line) is None

    def test_the_echoed_command_does_not_count(self) -> None:
        assert stop_reason("$ echo error: x permission denied\n$", "$") is None
