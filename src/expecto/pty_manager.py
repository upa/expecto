import contextlib
import os
import pty

NESTING_ENV_VAR = "EXPECTO_ACTIVE"


class PTYManager:
    def __init__(self) -> None:
        self.master_fd: int | None = None
        self.child_pid: int | None = None

    def spawn(self, command: str | list[str]) -> None:
        pid, fd = pty.fork()
        if pid == 0:
            os.environ[NESTING_ENV_VAR] = "1"
            argv = [command] if isinstance(command, str) else command
            os.execvp(argv[0], argv)
        self.child_pid = pid
        self.master_fd = fd

    def wait(self) -> int:
        if self.child_pid is None:
            return 0
        _, status = os.waitpid(self.child_pid, 0)
        return os.waitstatus_to_exitcode(status)

    def close(self) -> None:
        if self.master_fd is not None:
            with contextlib.suppress(OSError):
                os.close(self.master_fd)
            self.master_fd = None
