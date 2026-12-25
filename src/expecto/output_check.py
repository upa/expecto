from __future__ import annotations

import re

# Signs that a command failed or waits for input, so that the commands
# after it are not typed. The list need not be complete: a miss only means
# that the next command is typed, and a false match only returns control to
# the LLM early.
_ERROR_PATTERNS: list[str] = [
    r"\bcommand not found\b",
    r"\bunknown command\b",
    r"\bno such file or directory\b",
    r"\bpermission denied\b",
    r"\boperation not permitted\b",
    r"\bsyntax error\b",
    r"\bconnection (refused|timed out|reset|closed)\b",
    r"\bcould not resolve\b",
    r"\bhost key verification failed\b",
    r"^\s*%\s*(invalid|incomplete|ambiguous|unknown|unrecognized|error|bad)\b",
    r"^\s*(\S+: )*(error|fatal|fatal error)(:|\[)",
    r"^make(\[\d+\])?: \*\*\*",
    r"^Traceback \(most recent call last\):",
]

# Matched against the line the cursor is on.
_INPUT_PROMPT_PATTERNS: list[str] = [
    r"\b(password|passphrase|passcode)\b[^:]*:\s*$",
    r"[\[(]\s*y(es)?\s*/\s*n(o)?\b[^\])]*[\])]",
    r"\[confirm\]",
    r"-+\s*\(?more\b.*-+",
    r"^\(END\)",
    r"^>\s*$",
]

_ERRORS = re.compile("|".join(_ERROR_PATTERNS), re.IGNORECASE | re.MULTILINE)
_INPUT_PROMPTS = re.compile("|".join(_INPUT_PROMPT_PATTERNS), re.IGNORECASE)


def stop_reason(output: str, cursor_line: str) -> str | None:
    """Why the next command should not be typed after this output, or
    None. `output` starts with the line that echoes the command."""
    _, _, produced = output.partition("\n")
    if _ERRORS.search(produced):
        return "error message detected"
    if _INPUT_PROMPTS.search(cursor_line):
        return "input prompt detected"
    return None
