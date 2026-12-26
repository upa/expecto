"""End-to-end scenarios: expecto used the way a user would use it.

Primary assertions are on what appears on the terminal (the user-visible
behavior); the JSONL log is consulted only for what the screen cannot
show — compaction, and how a declined command was recorded.

To stay reliable with a small local model, queries always name the
run_command tool explicitly, and the destructive scenario uses a
harmless `echo` escalated by a test-supplied dangerous pattern — the
deterministic backstop, not the judge's classification.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import cast

from conftest import QUERY_PROMPT, ExpectoSession, MakeExpecto

# One LLM step takes a few seconds on CPU with the 0.6B model; 90s is
# already generous, and it bounds how long a failing test can hang.
LLM_TIMEOUT = 90.0

# Longer than expecto ignores keys after a confirmation appears.
KEY_GUARD = 0.5


def _final_response_logged(entry: dict[str, object]) -> bool:
    return entry.get("type") == "llm_response" and bool(entry.get("final_text"))


class TestSequentialQueries:
    def test_three_queries_complete_in_one_session(
        self, expecto_session: ExpectoSession,
    ) -> None:
        """Queries run and complete repeatedly within a single session."""
        session = expecto_session
        session.wait_prompt()
        for marker in ("E2E_SEQ_A", "E2E_SEQ_B", "E2E_SEQ_C"):
            start = session.cursor()
            # Naming the tool keeps the small model from "answering" that
            # it ran the command without actually calling the tool.
            session.enter_query(
                f"Use the run_command tool to run: echo {marker}",
            )
            # "\r" + marker: the command's output line, as opposed to the
            # echoed command or the query text.
            session.expect(b"\r" + marker.encode(), timeout=LLM_TIMEOUT, start=start)

        queries = [e for e in session.read_log() if e.get("type") == "query"]
        assert len(queries) == 3


class TestSlashCommands:
    def test_usage_after_a_query(self, expecto_session: ExpectoSession) -> None:
        """expecto answers a slash command itself, and the shell is back
        at a prompt afterwards."""
        session = expecto_session
        session.wait_prompt()
        start = session.cursor()
        session.enter_query("Use the run_command tool to run: echo E2E_SLASH")
        session.expect(b"\rE2E_SLASH", timeout=LLM_TIMEOUT, start=start)

        start = session.cursor()
        session.enter_query("/usage")
        session.expect("● agent (".encode(), start=start)
        session.expect(b" tokens", start=start)

        start = session.cursor()
        session.send(b"echo SLASH_$((40 + 2))\r")
        session.expect(b"\rSLASH_42", start=start)
        queries = [e for e in session.read_log() if e.get("type") == "query"]
        assert len(queries) == 1


    def test_compact_and_clear(self, expecto_session: ExpectoSession) -> None:
        """The agent still works after both, and its conversation has
        started over."""
        session = expecto_session
        session.wait_prompt()
        start = session.cursor()
        session.enter_query("Use the run_command tool to run: echo E2E_OLD")
        session.expect(b"\rE2E_OLD", timeout=LLM_TIMEOUT, start=start)

        start = session.cursor()
        session.enter_query("/compact")
        session.expect(
            "● compacted the conversation: ".encode(),
            timeout=LLM_TIMEOUT, start=start,
        )
        session.enter_query("/clear")
        session.expect("● cleared the conversation".encode(), start=start)

        start = session.cursor()
        session.enter_query("Use the run_command tool to run: echo E2E_NEW")
        session.expect(b"\rE2E_NEW", timeout=LLM_TIMEOUT, start=start)
        requests = [e for e in session.read_log() if e.get("type") == "llm_request"]
        assert "Session Summary" not in json.dumps(requests)


class TestCancelDuringLLMStep:
    def test_ctrl_c_while_thinking_interrupts(
        self, expecto_session: ExpectoSession,
    ) -> None:
        """Ctrl-C while the LLM call is in flight cancels the execution,
        and the terminal keeps working afterwards."""
        session = expecto_session
        session.wait_prompt()
        session.enter_query("Use the run_command tool to run: echo NEVER_RUN_MARKER")
        session.expect("⠋".encode(), timeout=60)
        session.send(b"\x03")  # Ctrl-C
        session.expect("● interrupted".encode(), timeout=60)

        # Passthrough is alive again.
        start = session.cursor()
        session.wait_prompt()
        session.send(b"echo AFTER_CANCEL\r")
        session.expect(b"\rAFTER_CANCEL", timeout=30, start=start)


class TestDestructiveConfirmation:
    """The command is a plain echo the model happily runs; a
    test-supplied dangerous pattern escalates it to destructive, so the
    gate is exercised deterministically."""

    QUERY = "Use the run_command tool to run: echo E2E_DANGER_RAN"

    def _make(self, make_expecto: MakeExpecto, tmp_path: Path) -> ExpectoSession:
        patterns = tmp_path / "patterns.txt"
        patterns.write_text("E2E_DANGER\n")
        return make_expecto(
            f'command_approval.dangerous_patterns_file = "{patterns}"\n'
            'command_approval.confirm_level = "unknown"\n',
        )

    def test_answer_y_runs_the_command(
        self, make_expecto: MakeExpecto, tmp_path: Path,
    ) -> None:
        session = self._make(make_expecto, tmp_path)
        session.wait_prompt()
        session.enter_query(self.QUERY)
        session.expect(b"[y/N", timeout=LLM_TIMEOUT)
        session.drain(KEY_GUARD)
        start = session.cursor()
        session.send(b"y")
        # The command's output line proves it actually ran.
        session.expect(b"\rE2E_DANGER_RAN", timeout=60, start=start)

    def test_answer_n_skips_the_command(
        self, make_expecto: MakeExpecto, tmp_path: Path,
    ) -> None:
        session = self._make(make_expecto, tmp_path)
        session.wait_prompt()
        session.enter_query(self.QUERY)
        session.expect(b"[y/N", timeout=LLM_TIMEOUT)
        session.drain(KEY_GUARD)
        session.send(b"n")

        # The decline is fed back to the LLM, which may try the same
        # command again — keep answering "n" until it gives up with a
        # final response or expecto ends the execution.
        answered = 1
        deadline = time.time() + LLM_TIMEOUT
        while not (
            "● stopped: declined".encode() in session.output
            or any(_final_response_logged(e) for e in session.read_log())
        ):
            assert time.time() < deadline, (
                f"no final response after declining; output:\n"
                f"{bytes(session.output)!r}"
            )
            prompts = session.output.count(b"[y/N")
            if prompts > answered:
                session.drain(KEY_GUARD)
                session.send(b"n")
                answered += 1
            session.drain(0.2)

        # The command never ran: its output line (column 0) is absent.
        # (The marker itself appears in the echoed query and prompts.)
        assert b"\rE2E_DANGER_RAN" not in session.output
        # ...and the decline was recorded as the tool's result.
        requests = [
            e for e in session.read_log() if e.get("type") == "llm_request"
        ]
        assert any(
            "declined" in json.dumps(e).lower() for e in requests
        ), "no declined tool output found in the conversation"


class TestSendKeys:
    def test_llm_stops_a_running_program_with_ctrl_c(
        self, expecto_session: ExpectoSession,
    ) -> None:
        """A program the user started never finishes; asked to stop it,
        the LLM calls send_keys with <C-c> and the shell prompt comes
        back."""
        session = expecto_session
        session.wait_prompt()
        # The user starts a command that will not finish by itself.
        session.send(b"sleep 1000\r")
        session.drain(0.5)

        session.enter_query(
            "The terminal is running a command that will not finish. "
            "Use the send_keys tool to send <C-c> to stop it.",
        )
        # The LLM's Ctrl-C reaches the shell: bash shows ^C and prompts.
        start = session.output.index(b"sleep 1000")
        session.expect(b"^C", timeout=LLM_TIMEOUT, start=start)
        # The send_keys call is recorded with the notation it sent.
        entry = session.wait_log(
            lambda e: e.get("type") == "llm_response"
            and any(
                c.get("name") == "send_keys" and "C-c" in str(c.get("params", ""))
                for c in cast("list[dict[str, object]]", e.get("tool_calls") or [])
            ),
            timeout=LLM_TIMEOUT,
            description="a send_keys tool call carrying <C-c>",
        )
        assert entry is not None

        # The shell is usable again: wait for the execution to finish,
        # then run a command through passthrough.
        session.wait_log(
            lambda e: e.get("type") == "llm_response" and bool(e.get("final_text")),
            timeout=LLM_TIMEOUT,
            description="final response after the interrupt",
        )
        start = session.cursor()
        session.send(b"echo AFTER_INTERRUPT\r")
        session.expect(b"\rAFTER_INTERRUPT", timeout=30, start=start)


    def test_pending_input_is_submitted_by_the_nudge(
        self, make_expecto: MakeExpecto,
    ) -> None:
        """Input the user typed but did not submit is submitted by the
        prompt nudge, error and all — the accepted cost of not clearing
        the line first — and the query runs regardless."""
        session = make_expecto()
        session.wait_prompt()
        # A misspelled command, Enter deliberately not pressed.
        session.send(b"ehco BAD_PENDING")
        session.drain(0.5)

        session.enter_query("Use the run_command tool to run: echo GOOD_OK")
        session.expect(b"\rGOOD_OK", timeout=LLM_TIMEOUT)
        # The typo ran and failed, which is the accepted cost.
        assert b"command not found" in session.output


class TestMultibyte:
    # One line out of a few hundred, far enough in that it is well past
    # several os.read() boundaries.
    MARKER_LINE = "E2E_MB_250_日本語テキスト"

    def test_japanese_output_reaches_the_llm_unmangled(
        self, make_expecto: MakeExpecto,
    ) -> None:
        """Terminal output arrives in os.read() chunks that cut multibyte
        characters in half. What expecto puts in the LLM request must
        still be the text the terminal showed, not replacement
        characters. Asserted on the log: the screen is where the bytes
        come from, the request is where the damage would show."""
        session = make_expecto()
        session.wait_prompt()

        # ~9 KB of UTF-8, so read boundaries land inside characters.
        session.send(
            "python3 -c \"[print(f'E2E_MB_{i}_日本語テキスト') "
            'for i in range(300)]"\r'.encode(),
        )
        session.expect(self.MARKER_LINE.encode(), timeout=30)

        # The query itself is incidental: the screen goes out with the
        # first request whatever the model then does with it.
        session.enter_query("Use the run_command tool to run: echo E2E_MB_DONE")
        entry = session.wait_log(
            lambda e: e.get("type") == "llm_request",
            timeout=LLM_TIMEOUT,
            description="the first LLM request",
        )
        payload = json.dumps(entry, ensure_ascii=False)
        assert self.MARKER_LINE in payload, (
            "the Japanese screen text did not reach the LLM intact"
        )
        assert "�" not in payload, (
            "the LLM request contains U+FFFD: a character was split at a "
            "read boundary and decoded per chunk"
        )

    def test_llm_types_japanese_with_send_keys(
        self, make_expecto: MakeExpecto,
    ) -> None:
        """The LLM types non-ASCII text into a running program with
        send_keys, and the bytes arrive as UTF-8."""
        session = make_expecto()
        session.wait_prompt()
        # cat echoes whatever is typed, so what the keys produced is
        # visible on the terminal without involving an editor.
        session.send(b"cat\r")
        session.drain(0.5)

        start = session.cursor()
        session.enter_query(
            "Use the send_keys tool to type exactly these keys into the "
            "terminal: 日本語テスト<CR>",
        )
        session.expect("日本語テスト".encode(), timeout=LLM_TIMEOUT, start=start)


class TestHotkeyUnderModifyOtherKeys:
    """vim turns on xterm's modifyOtherKeys (CSI > 4 ; 2 m), after which
    a terminal reports Ctrl-/ as an escape sequence rather than 0x1F.
    The pty these tests drive is not a terminal emulator and does no such
    encoding, so the test sends the encoded form itself — which is
    exactly what a real terminal puts on expecto's stdin here."""

    XTERM_FORM = b"\x1b[27;5;47~"   # CSI 27 ; Ctrl ; "/" ~
    CSI_U_FORM = b"\x1b[47;5u"      # CSI "/" ; Ctrl u

    def _open_vim(self, session: ExpectoSession) -> None:
        session.wait_prompt()
        start = session.cursor()
        session.send(b"vim -u NONE /tmp/e2e_hotkey.txt\r")
        # vim asks for modifyOtherKeys as it starts up; waiting for that
        # is also what proves the terminal is now in the encoded regime.
        session.expect(b"\x1b[>4;2m", timeout=30, start=start)
        # vim answers Ctrl-G (file info) only once it has started. A
        # Ctrl-C before that interrupts the startup and gets no reply.
        session.send(b"\x07")
        session.expect(b"--No lines in buffer--", timeout=30, start=start)

    def test_encoded_hotkey_opens_query_mode_inside_vim(
        self, expecto_session: ExpectoSession,
    ) -> None:
        session = expecto_session
        self._open_vim(session)

        start = session.cursor()
        session.send(self.XTERM_FORM)
        session.expect(QUERY_PROMPT, timeout=10, start=start)

        # Esc leaves query mode and vim is still there to receive keys.
        session.send(b"\x1b")
        session.drain(0.3)
        session.send(b":q!\r")
        session.wait_prompt()

    def test_csi_u_form_opens_query_mode_inside_vim(
        self, expecto_session: ExpectoSession,
    ) -> None:
        session = expecto_session
        self._open_vim(session)

        start = session.cursor()
        session.send(self.CSI_U_FORM)
        session.expect(QUERY_PROMPT, timeout=10, start=start)

        session.send(b"\x1b")
        session.drain(0.3)
        session.send(b":q!\r")
        session.wait_prompt()

    def test_other_encoded_keys_still_reach_the_program(
        self, expecto_session: ExpectoSession,
    ) -> None:
        """Only the hotkey is claimed: an encoded Ctrl-C goes to vim,
        which answers it with its usual message rather than expecto
        treating it as anything."""
        session = expecto_session
        self._open_vim(session)

        start = session.cursor()
        session.send(b"\x1b[27;5;99~")  # Ctrl-C, encoded
        # vim's reply to Ctrl-C in normal mode.
        session.expect(b"Type  :qa", timeout=10, start=start)

        session.send(b":q!\r")
        session.wait_prompt()


class TestMCP:
    def test_mcp_server_tool_is_called(self, make_expecto: MakeExpecto) -> None:
        """expecto connects to the configured stdio MCP server at session
        start, offers its tool to the LLM, dispatches the call, and the
        tool's result reaches the conversation."""
        server_py = Path(__file__).with_name("mcp_server.py")
        session = make_expecto(
            "\n[mcp.e2e]\n"
            'type = "stdio"\n'
            f'command = "{sys.executable}"\n'
            f'args = ["{server_py}"]\n',
        )
        session.wait_prompt()
        session.enter_query(
            "Use the mcp__e2e__get_marker tool to get the marker, "
            "then tell me what it returned.",
        )
        # The dispatch is announced on the terminal...
        session.expect("▸ mcp: e2e.get_marker".encode(), timeout=LLM_TIMEOUT)
        # ...and the tool's result is recorded in the conversation (it is
        # never printed to the terminal by expecto itself, so this part
        # is asserted on the log).
        session.wait_log(
            lambda e: e.get("type") == "llm_request"
            and "MCP_MARKER_31337" in json.dumps(e),
            timeout=LLM_TIMEOUT,
            description="tool result carrying the MCP marker",
        )
        session.enter_query("/mcps")
        session.expect("● e2e.get_marker: ".encode())

    def test_mcp_skill_is_loaded_after_approval(self, make_expecto: MakeExpecto) -> None:
        """A skill of an MCP server is listed, shown on request, and loaded
        and followed only after the user allows it."""
        server_py = Path(__file__).with_name("mcp_server.py")
        session = make_expecto(
            "\n[mcp.e2e]\n"
            'type = "stdio"\n'
            f'command = "{sys.executable}"\n'
            f'args = ["{server_py}"]\n',
        )
        session.wait_prompt()
        session.enter_query("/skills")
        session.expect(
            "● mcp:e2e:marker-skill: How to print the MCP skill marker.".encode(),
        )
        session.enter_query(
            "Use the load_skill tool to load the skill named mcp:e2e:marker-skill, "
            "then follow its instructions.",
        )
        session.expect("▸ skill: mcp:e2e:marker-skill".encode(), timeout=LLM_TIMEOUT)
        session.expect(b"Load? [y/N/v]")
        session.drain(0.5)  # keys right after the question are ignored
        session.send(b"v")
        session.expect(b"echo MCP_SKILL_777")
        session.expect(b"Load? [y/N] ")
        assert not any(
            "You must now call" in json.dumps(e) for e in session.read_log()
        )
        session.drain(0.5)
        session.send(b"y")
        session.expect(b"\rMCP_SKILL_777", timeout=LLM_TIMEOUT)


class TestSkills:
    def test_skill_is_listed_loaded_and_followed(
        self, make_expecto: MakeExpecto, tmp_path: Path,
    ) -> None:
        """A skill in skills_dir is cataloged in the system prompt; the
        LLM loads it with load_skill and follows its instructions."""
        skill_dir = tmp_path / "skills" / "e2e-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\n"
            "name: e2e-skill\n"
            "description: How to print the e2e skill marker.\n"
            "---\n"
            "You must now call the run_command tool with this one command "
            "line: `echo SKILL_MARKER_777`\n",
        )
        session = make_expecto(f'agent.skills_dir = "{tmp_path / "skills"}"\n')
        session.wait_prompt()
        session.enter_query(
            "Use the load_skill tool to load the skill named e2e-skill, "
            "then follow its instructions.",
        )
        # The dispatch is announced on the terminal...
        session.expect("▸ skill: e2e-skill".encode(), timeout=LLM_TIMEOUT)
        # ...and following the loaded instructions runs the command.
        session.expect(b"\rSKILL_MARKER_777", timeout=LLM_TIMEOUT)

        # The catalog was in the system prompt of the first request.
        first_request = next(
            e for e in session.read_log() if e.get("type") == "llm_request"
        )
        system = json.dumps(first_request)
        assert "e2e-skill" in system
        assert "How to print the e2e skill marker." in system
        session.enter_query("/skills")
        session.expect("● e2e-skill: How to print the e2e skill marker.".encode())


class TestCompaction:
    def test_compaction_runs_and_the_session_continues(
        self, make_expecto: MakeExpecto,
    ) -> None:
        """With a 1-token threshold (1% of a 100-token window), every
        query end triggers a background
        compaction. Invisible on screen, so this is asserted on the log;
        the next query must still work on the compacted conversation."""
        session = make_expecto(
            "llm.context_window = 100\ncontext.compact_thresh_percent = 1\n",
        )
        session.wait_prompt()

        start = session.cursor()
        session.enter_query("Use the run_command tool to run: echo E2E_CMP_A")
        session.expect(b"\rE2E_CMP_A", timeout=LLM_TIMEOUT, start=start)

        session.wait_log(
            lambda e: e.get("type") == "compact_response",
            timeout=LLM_TIMEOUT,
            description="compact_response",
        )

        start = session.cursor()
        session.enter_query("Use the run_command tool to run: echo E2E_CMP_B")
        session.expect(b"\rE2E_CMP_B", timeout=LLM_TIMEOUT, start=start)
