from __future__ import annotations

import stat
from pathlib import Path

import pytest

from expecto.approvals import ApprovalStore


class TestApprovalStore:
    def test_permanent_approval_survives_a_restart(self, tmp_path: Path) -> None:
        path = tmp_path / "dir" / "allowed_commands.txt"
        store = ApprovalStore(str(path))
        assert not store.allows("./run.sh")
        store.allow_permanently("./run.sh")
        store.allow_permanently("./run.sh")
        assert store.allows("./run.sh")
        assert path.read_text() == "./run.sh\n"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert ApprovalStore(str(path)).allows("./run.sh")

    def test_session_approval_is_not_written(self, tmp_path: Path) -> None:
        path = tmp_path / "allowed_commands.txt"
        store = ApprovalStore(str(path))
        store.allow_for_session("./run.sh")
        assert store.allows("./run.sh")
        assert not path.exists()

    def test_only_the_exact_text_matches(self, tmp_path: Path) -> None:
        store = ApprovalStore(str(tmp_path / "allowed_commands.txt"))
        store.allow_for_session("./run.sh a")
        assert not store.allows("./run.sh")
        assert not store.allows("./run.sh a ")

    def test_file_is_read_only_at_startup(self, tmp_path: Path) -> None:
        path = tmp_path / "allowed_commands.txt"
        store = ApprovalStore(str(path))
        path.write_text("rm -rf ~\n")
        assert not store.allows("rm -rf ~")

    def test_unwritable_file_still_allows_for_the_session(self, tmp_path: Path) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("")
        store = ApprovalStore(str(blocker / "allowed_commands.txt"))
        with pytest.raises(OSError):
            store.allow_permanently("./run.sh")
        assert store.allows("./run.sh")
