from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from expecto.io_relay import IORelay
    from expecto.mcp_client import MCPSkill, MCPSkillRef
    from expecto.safeguard import Safeguard
    from expecto.screen_buffer import ScreenBuffer, ScreenMark
    from expecto.skills import Skill

from expecto.config import CHARS_PER_TOKEN, DEFAULT_CONTEXT_WINDOW
from expecto.fdio import write_all
from expecto.keys import parse_key_units
from expecto.llm_client import (
    LoadSkillParams,
    MCPToolParams,
    ParsedToolCall,
    RunCommandParams,
    SendKeysParams,
    StepResult,
    WaitParams,
)
from expecto.markdown import MarkdownRenderer
from expecto.mcp_client import (
    TOOL_NAME_PREFIX,
    MCPSkillError,
    MCPSkillMismatchError,
)
from expecto.safeguard import Decision, check_command
from expecto.settle import SettleResult, ShellState
from expecto.skills import (
    SKILL_FILE,
    render_mcp_skill,
    render_mcp_skill_file,
    render_skill,
    render_skill_file,
)
from expecto.style import (
    Mark,
    fresh_line,
    horizontal_rule,
    one_line,
    sgr,
    show,
    spinner,
)

T = TypeVar("T")

# This many declined calls in a row end the execution.
MAX_DECLINES = 3

DECLINED_TOOL_OUTPUT = (
    "The command was not executed: the user declined to run it. "
    "Take a different approach, or stop calling tools and explain why the "
    "goal cannot be achieved without it."
)

DECLINED_SKILL_OUTPUT = (
    "The skill was not loaded: the user declined it. Do not load it again. "
    "Continue without it, or stop calling tools and explain why the goal "
    "cannot be achieved without it."
)

INTERRUPTED_TOOL_OUTPUT = (
    "The task was interrupted by the user before this call was executed."
)

UNFINISHED_NOTE = (
    "\n[Note] The command does not appear to have finished. If it is still "
    "running, call wait. If it is waiting for input, answer it with send_keys."
)

# What a truncation note suggests for getting at the omitted middle.
COMMAND_TRUNCATION_HINT = (
    "If you need the omitted part, run a command that prints only that part "
    "(e.g. with head, tail, grep, or sed -n) when it is safe to run again."
)
MCP_TRUNCATION_HINT = (
    "If you need the omitted part, call the tool again with arguments that "
    "narrow its result, if it offers any."
)
SKILL_TRUNCATION_HINT = (
    "The omitted part cannot be loaded. If it could matter, tell the user "
    "that the skill is too long instead of guessing what it says."
)

_LABEL_MAX_CHARS = 200
_ERROR_MAX_CHARS = 400


def _truncate_middle(text: str, max_chars: int) -> str:
    """Cut text longer than max_chars down to its beginning and its end.

    The budget is split evenly between the head and the tail (the first
    error and the command echo, the last output and the prompt), and the
    middle becomes one marker line. Both cuts fall on line boundaries so no
    line is shown half; a line too long for that is cut mid-line."""
    if len(text) <= max_chars:
        return text
    head_budget = max_chars // 2
    tail_budget = max_chars - head_budget
    head_end = text.rfind("\n", 0, head_budget + 1)
    if head_end <= 0:
        head_end = head_budget
    tail_start = text.find("\n", len(text) - tail_budget - 1) + 1
    if tail_start <= head_end or tail_start >= len(text):
        tail_start = len(text) - tail_budget
    omitted = tail_start - head_end
    return (
        text[:head_end].rstrip("\n")
        + f"\n[... {omitted} chars truncated ...]\n"
        + text[tail_start:]
    )


def _truncation_note(text: str, hint: str = "") -> str:
    """The note appended to a tool result whose text was truncated."""
    total_lines = text.count("\n") + 1
    note = (
        f"\n[Note] The output was truncated: {total_lines} lines, "
        f"{len(text)} chars in total; only the beginning and the end are shown."
    )
    return f"{note} {hint}" if hint else note


class MCPCaller(Protocol):
    """The MCP servers, as seen by the Executor."""

    @property
    def skills(self) -> list[MCPSkill]: ...

    async def call(self, qualified_name: str, arguments: dict[str, object]) -> str: ...

    def find_skill(self, name: str) -> MCPSkillRef | None: ...

    async def get_skill(self, ref: MCPSkillRef) -> MCPSkill: ...

    async def read_skill_file(self, skill: MCPSkill, path: str = ...) -> str: ...


def _mcp_label(qualified_name: str) -> str:
    """"mcp__SERVER__tool" as the "SERVER.tool" shown on screen."""
    parts = qualified_name.split("__", 2)
    if len(parts) == 3 and parts[0] == TOOL_NAME_PREFIX:
        return f"{parts[1]}.{parts[2]}"
    return qualified_name


class LLMStepper(Protocol):
    """The conversation-owning LLM client, as seen by the Executor.

    The client keeps the whole message history (queries, tool calls and
    outputs, final responses) and compacts it transparently; the Executor
    only starts queries, records tool outputs, and steps."""

    async def start_query(
        self,
        query: str,
        *,
        screen_text: str,
        new_output: str | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> StepResult: ...

    def add_tool_output(self, call_id: str, output: str) -> None: ...

    async def step(
        self, on_delta: Callable[[str], None] | None = None,
    ) -> StepResult: ...

    def finish_query(self) -> None: ...


class ReviewEvents(Protocol):
    """What the judge is told between reviews, as seen by the Executor."""

    def record_goal(self, goal: str) -> None: ...

    def record_command(self, status: str) -> None: ...

    def record_send_keys(self, keys: str) -> None: ...

    def record_mcp_call(self, name: str, arguments: dict[str, object]) -> None: ...

    def record_mcp_skill(self, name: str) -> None: ...


class _StreamingFinal:
    """Streams the final response text to the outer tty as it arrives,
    between two horizontal rules.

    Created per step. On the first delta it erases the spinner
    overlay (the cursor was saved right before the overlay was drawn)
    and draws the upper rule; close() draws the lower one."""

    def __init__(self, stdout_fd: int) -> None:
        self._stdout_fd = stdout_fd
        self._markdown = MarkdownRenderer()
        self._held = ""  # line feeds that more text may follow
        self.started = False

    def on_delta(self, delta: str) -> None:
        if not delta:
            return
        if not self.started:
            self.started = True
            fd = self._stdout_fd
            start = f"\x1b8\x1b[J{fresh_line(fd)}{sgr()}{horizontal_rule(fd)}\r\n"
            write_all(fd, start.encode())
        self._write(self._markdown.feed(delta.replace("\r\n", "\n")))

    def close(self) -> None:
        if self.started:
            self.started = False
            self._write(self._markdown.flush())
            end = f"\r\n{horizontal_rule(self._stdout_fd)}\x1b[0m"
            write_all(self._stdout_fd, end.encode())

    def interrupt(self) -> None:
        """Leave the partial text on the screen: rewinding is unreliable
        once it may have scrolled."""
        if self.started:
            self._write(self._markdown.flush())
            write_all(self._stdout_fd, b"\x1b[0m")

    def _write(self, text: str) -> None:
        text = self._held + text
        shown = text.rstrip("\n")
        self._held = text[len(shown):]
        # The outer tty is in raw mode (no ONLCR); normalize to "\r\n".
        write_all(self._stdout_fd, shown.replace("\n", "\r\n").encode())


class Executor:
    def __init__(
        self,
        llm_client: LLMStepper,
        screen_buffer: ScreenBuffer,
        write_to_pty: Callable[[bytes], None],
        stdout_fd: int,
        relay: IORelay,
        safeguard: Safeguard,
        judge: ReviewEvents,
        settle_ms: int = 500,
        settle_timeout_ms: int = 30000,
        new_output_max_chars: int = 20000,
        mcp: MCPCaller | None = None,
        skills: list[Skill] | None = None,
        type_interval_ms: float = 10.0,
        tool_output_max_chars: int = (
            DEFAULT_CONTEXT_WINDOW * 4 // 100 * CHARS_PER_TOKEN
        ),
    ) -> None:
        self._llm = llm_client
        self._screen = screen_buffer
        self._write_to_pty = write_to_pty
        self._stdout_fd = stdout_fd
        self._relay = relay
        self._safeguard = safeguard
        self._judge = judge
        self._settle_ms = settle_ms
        self._settle_timeout_ms = settle_timeout_ms
        self._new_output_max_chars = new_output_max_chars
        self._mcp = mcp
        self._skills: dict[str, Skill] = {s.name: s for s in skills or []}
        # The skills loaded from MCP servers. Their other files are read as
        # these entries describe them, not as the server does by then.
        self._loaded_mcp_skills: dict[MCPSkillRef, MCPSkill] = {}
        self._type_interval_ms = type_interval_ms
        self._tool_output_max_chars = tool_output_max_chars

        # Where the previous execution ended: the next query sends only
        # the terminal output produced after this point.
        self._last_mark: ScreenMark | None = None
        # The terminal as the LLM last saw it: the wait tool returns the
        # output produced after this point.
        self._seen_mark: ScreenMark = screen_buffer.mark()
        # Whether this execution still owes the terminal a prompt nudge
        # (see _nudge_prompt).
        self._nudge_pending: bool = False
        # Whether this execution has typed anything (see execute()).
        self._typed: bool = False
        self._declines: int = 0

    async def _thinking(
        self, awaitable: Awaitable[T], stream: _StreamingFinal | None = None,
    ) -> T:
        """Await with a spinner shown and pty reading paused, so that child
        output cannot corrupt it. A streaming final display that has started
        replaces the spinner."""
        self._relay.pause_pty()
        try:
            async with spinner(
                self._stdout_fd, lambda: stream is not None and stream.started,
            ):
                return await awaitable
        finally:
            self._relay.resume_pty()

    async def execute(self, query: str) -> None:
        """Run one execution (the LLM command-execute-observe loop) on the
        session-long conversation held by the LLM client. Runs as the
        relay's execution task; user Ctrl-C arrives as task cancellation."""
        stream: _StreamingFinal | None = None
        # The terminal is nudged for a fresh prompt only when a command is
        # actually about to be injected (see _nudge_prompt); until then the
        # terminal is left exactly as the user had it.
        self._nudge_pending = True
        self._typed = False
        self._declines = 0
        self._judge.record_goal(query)
        try:
            # Let any output still in flight settle, so the LLM sees a
            # stable screen. Nothing is written to the pty here.
            await self._relay.wait_settle(self._settle_ms, self._settle_timeout_ms)

            result: StepResult | None = None
            # No step limit: the loop runs until the LLM answers without
            # a tool call, or the user interrupts it with Ctrl-C.
            while True:
                stream = _StreamingFinal(self._stdout_fd)
                if result is None:
                    # First step of the query. The client picks the
                    # context: the full screen on a fresh conversation
                    # (session start / right after a compaction), the new
                    # output since the previous task otherwise.
                    coro = self._llm.start_query(
                        query,
                        screen_text=self._cap_tail(self._screen.get_text()),
                        new_output=self._new_output_since_last(),
                        on_delta=stream.on_delta,
                    )
                    self._seen_mark = self._screen.mark()
                else:
                    coro = self._llm.step(on_delta=stream.on_delta)
                result = await self._thinking(coro, stream=stream)

                if not result.tool_calls:
                    if not stream.started:
                        stream.on_delta(result.final_text or "")
                    if stream.started:
                        stream.close()
                    else:
                        show(
                            self._stdout_fd, Mark.PROBLEM,
                            "Error: empty response from the LLM",
                            start=fresh_line(self._stdout_fd),
                        )
                    return
                # Text alongside tool calls (the model narrating before a
                # call) has already been streamed; end the open message.
                stream.close()

                index = 0
                try:
                    for index, call in enumerate(result.tool_calls):
                        await self._run_tool_call(call)
                        if self._declines >= MAX_DECLINES:
                            for missed in result.tool_calls[index + 1:]:
                                self._llm.add_tool_output(
                                    missed.call_id, DECLINED_TOOL_OUTPUT,
                                )
                            show(
                                self._stdout_fd, Mark.NOTICE,
                                f"stopped: declined {MAX_DECLINES} times",
                                start=fresh_line(self._stdout_fd),
                            )
                            return
                except asyncio.CancelledError:
                    # _run_tool_call records its own call on every exit
                    # path; record the calls that never started so the
                    # conversation is not left with an unanswered call.
                    for missed in result.tool_calls[index + 1:]:
                        self._llm.add_tool_output(
                            missed.call_id, INTERRUPTED_TOOL_OUTPUT,
                        )
                    raise
        except asyncio.CancelledError:
            if stream is not None:
                stream.interrupt()
            # The child's echo of the Ctrl-C sent below goes to its own line.
            show(
                self._stdout_fd, Mark.NOTICE, "interrupted",
                start=fresh_line(self._stdout_fd), end="\r\n" if self._typed else "",
            )
            if self._typed:
                # Whether a command is still running is not always known.
                with contextlib.suppress(OSError):
                    self._write_to_pty(b"\x03")
            raise
        finally:
            self._relay.flush_sgr_reset()
            # The pty (or the whole session) may already be gone when we
            # get here through cancellation at EOF.
            with contextlib.suppress(OSError):
                self._write_to_pty(b"\n")
            # Track where this execution ended so the next query can send
            # only the terminal output produced in between.
            self._last_mark = self._screen.mark()
            # The query is over (done, stopped, or interrupted); let the
            # client compact the conversation in the background if needed.
            self._llm.finish_query()

    async def _nudge_prompt(self) -> None:
        """Give the shell a fresh prompt before the first command of this
        execution is injected: the query line took over the previous one
        on the outer tty, so without this the command would appear on a
        line with no prompt.

        Just a newline. Input the user typed but did not submit is
        therefore submitted by it, and may well fail — accepted: clearing
        it first (Ctrl-U) makes the shell repaint the line by absolute
        arithmetic against a line it believes is shorter than what is on
        screen, which eats part of the query text.

        A newline still assumes a line-oriented child, so this runs only
        right before a command is actually injected — never at query
        start, where the terminal may be showing a full-screen program.
        Once send_keys has been used it is skipped entirely: the LLM is
        driving whatever is on screen, and a newline is its business.
        """
        if not self._nudge_pending:
            return
        self._nudge_pending = False
        self._screen.shell_state = ShellState.INIT
        self._write_to_pty(b"\n")
        await self._wait_finish()

    def _new_output_since_last(self) -> str | None:
        """Terminal output produced since the previous execution ended
        (the user's manual activity between queries), tail-capped at
        new_output_max_chars."""
        if self._last_mark is None:
            return None
        text = self._screen.get_text_since(self._last_mark)
        if not text.strip():
            return None
        return self._cap_tail(text)

    def _cap_tail(self, text: str) -> str:
        """Cap terminal context at new_output_max_chars, keeping the tail
        (the most recent output, closest to the query)."""
        if len(text) > self._new_output_max_chars:
            return (
                "[... earlier output truncated ...]\n"
                + text[len(text) - self._new_output_max_chars:]
            )
        return text

    async def _run_tool_call(self, call: ParsedToolCall) -> None:
        """Execute one tool call and record its output on the
        conversation. Every exit path — normal, declined, error, and
        cancellation — records exactly one output for the call, so the
        conversation never carries an unanswered tool call."""
        if call.params is None:
            self._llm.add_tool_output(call.call_id, f"Error: {call.error}")
            return

        if isinstance(call.params, LoadSkillParams):
            ref = self._mcp.find_skill(call.params.name) if self._mcp else None
            if ref is None:
                self._run_load_skill(call.call_id, call.params)
            else:
                await self._run_load_mcp_skill(call.call_id, ref, call.params.file)
            return

        if isinstance(call.params, MCPToolParams):
            await self._run_mcp_call(call.call_id, call.params)
            return

        if isinstance(call.params, RunCommandParams):
            await self._run_command(call.call_id, call.params.command)
            return

        if isinstance(call.params, WaitParams):
            await self._run_wait(call.call_id)
            return

        await self._run_send_keys(call.call_id, call.params)

    async def _run_command(self, call_id: str, command: str) -> None:
        """Have the command approved, then type it."""
        error = check_command(command)
        if error is not None:
            self._llm.add_tool_output(call_id, f"Error: {error}")
            return

        try:
            decision = await self._safeguard.approve(command)
            if decision is Decision.RUN and not self._nudge_pending:
                # Only the user's screen moves to a new line. A newline for
                # the child, as in _nudge_prompt, could confirm something:
                # it may be waiting at a prompt such as "[confirm]". The
                # column has to stay the child's, because a shell redraws
                # its command line relative to it.
                col = self._screen.get_cursor_col()
                move = f"\x1b[{col}C" if col else ""
                write_all(self._stdout_fd, f"\r\n{move}".encode())
            if decision is not Decision.DECLINE:
                await self._nudge_prompt()
        except asyncio.CancelledError:
            self._judge.record_command("interrupted by the user before it was typed")
            self._llm.add_tool_output(call_id, INTERRUPTED_TOOL_OUTPUT)
            raise
        if decision is Decision.DECLINE:
            self._declines += 1
            self._judge.record_command("declined by the user")
            self._llm.add_tool_output(call_id, DECLINED_TOOL_OUTPUT)
            return
        self._declines = 0

        self._typed = True
        mark = self._screen.mark()
        try:
            result = await self._type_command(command)
        except asyncio.CancelledError:
            self._judge.record_command("interrupted by the user")
            self._llm.add_tool_output(
                call_id,
                self._command_result(self._screen.get_text_since(mark))
                + "\n[Note] The user interrupted the task: "
                "Ctrl-C was sent to the terminal.",
            )
            raise

        self._judge.record_command(
            "typed, not finished yet" if result is SettleResult.UNFINISHED else "typed",
        )
        self._add_terminal_output(
            call_id, self._command_result(self._screen.get_text_since(mark)), result,
        )

    async def _run_wait(self, call_id: str) -> None:
        try:
            result = await self._wait_finish(typed=False)
        except asyncio.CancelledError:
            self._llm.add_tool_output(
                call_id,
                self._command_result(self._screen.get_text_since(self._seen_mark))
                + "\n[Note] The user interrupted the task.",
            )
            raise
        output = self._command_result(self._screen.get_text_since(self._seen_mark))
        self._add_terminal_output(call_id, output, result)

    async def _wait_finish(self, typed: bool = True) -> SettleResult:
        return await self._relay.wait_finish(
            self._settle_ms, self._settle_timeout_ms, typed,
        )

    def _add_terminal_output(
        self, call_id: str, output: str, result: SettleResult,
    ) -> None:
        if result is SettleResult.UNFINISHED:
            output += UNFINISHED_NOTE
        self._llm.add_tool_output(call_id, output)
        self._seen_mark = self._screen.mark()

    async def _type_command(self, command: str) -> SettleResult:
        """Type one command and Enter, and wait for it to finish.

        The echo is shown in expecto's color; the relay resets it right
        after the echoed Enter, or flush_sgr_reset() does when no newline
        arrives before settle / interrupt."""
        write_all(self._stdout_fd, sgr().encode())
        self._relay.arm_sgr_reset_at_newline()
        # What runs now may be a program that reports nothing, such as ssh
        # to a network device.
        self._screen.shell_state = ShellState.INIT
        try:
            await self._type_to_pty([char.encode() for char in command] + [b"\n"])
            # Measured from the last typed key, so typing time does not
            # count toward settle_timeout_ms.
            return await self._wait_finish()
        finally:
            self._relay.flush_sgr_reset()

    async def _run_send_keys(self, call_id: str, params: SendKeysParams) -> None:
        # The LLM is driving the terminal itself now; a later newline
        # would land inside whatever it is operating.
        self._nudge_pending = False
        try:
            units = parse_key_units(params.keys)
        except ValueError as exc:
            self._llm.add_tool_output(call_id, f"Error: {exc}")
            return

        self._judge.record_send_keys(params.keys)
        self._typed = True
        try:
            await self._type_to_pty(units)
            result = await self._wait_finish()
        except asyncio.CancelledError:
            self._llm.add_tool_output(
                call_id,
                self._screen_result()
                + "\n[Note] The task was interrupted by the user. "
                "Ctrl-C was sent to the terminal.",
            )
            raise

        self._add_terminal_output(call_id, self._screen_result(), result)

    async def _type_to_pty(self, units: list[bytes]) -> None:
        """Write a tool call's characters/keys to the pty. With a
        non-negative type_interval_ms they go one unit at a time, so the
        echo shows them being typed; each write yields to the event loop
        (even at 0 ms) so the relay pump can draw the echo in between."""
        if not units:
            return
        if self._type_interval_ms < 0:
            units = [b"".join(units)]
        delay = self._type_interval_ms / 1000
        for unit in units[:-1]:
            self._write_to_pty(unit)
            await asyncio.sleep(delay)
        if self._screen.shell_state is ShellState.READY:
            # That was the state before these keys.
            self._screen.shell_state = ShellState.INIT
        self._write_to_pty(units[-1])

    def _command_result(self, text: str) -> str:
        """The run_command tool result: the new output of the command."""
        shown = _truncate_middle(text, self._tool_output_max_chars)
        result = f"## Terminal Output\n```\n{shown}\n```"
        if shown != text:
            result += _truncation_note(text, COMMAND_TRUNCATION_HINT)
        return result

    def _screen_result(self) -> str:
        """The send_keys tool result: the visible screen plus the cursor,
        since keys usually drive a stateful screen (an editor, a pager, a
        prompt) where position matters more than a diff."""
        text = self._screen.get_visible_text()
        shown = _truncate_middle(text, self._tool_output_max_chars)
        row, col = self._screen.get_cursor()
        result = (
            f"## Terminal Screen\n```\n{shown}\n```\n"
            f"[Cursor] row {row + 1}, column {col + 1}"
        )
        if shown != text:
            result += _truncation_note(text)
        return result

    def _run_load_skill(self, call_id: str, params: LoadSkillParams) -> None:
        """Hand the LLM one of the user's skills, or a file bundled with
        it (docs/Skills.md).

        Synchronous, and read here rather than through run_command: the
        skills live on the machine expecto runs on, which is not
        necessarily where the terminal is connected."""
        skill = self._skills.get(params.name)
        if skill is None:
            from_mcp = self._mcp.skills if self._mcp is not None else []
            names = sorted([*self._skills, *(s.name for s in from_mcp)])
            available = ", ".join(names) or "(none)"
            self._llm.add_tool_output(
                call_id,
                f"Error: unknown skill: {params.name}. Available skills: {available}",
            )
            return

        label = f"{skill.name}/{params.file}" if params.file else skill.name
        show(self._stdout_fd, Mark.ACTION, f"skill: {label}", end="\r\n")

        if not params.file:
            self._llm.add_tool_output(call_id, render_skill(skill))
            return
        try:
            output = render_skill_file(skill, params.file)
        except (OSError, ValueError) as exc:
            bundled = ", ".join(skill.files) or "(none)"
            output = (
                f"Error: cannot read {params.file!r} from skill {skill.name}: {exc}. "
                f"Files bundled with this skill: {bundled}"
            )
        self._llm.add_tool_output(call_id, output)

    async def _run_load_mcp_skill(
        self, call_id: str, ref: MCPSkillRef, file: str,
    ) -> None:
        """Hand the LLM a skill from an MCP server, or another of its
        files, if the user allows it (docs/Skills.md §3)."""
        if file == SKILL_FILE:
            file = ""
        label = one_line(f"{ref.name}/{file}" if file else ref.name, _LABEL_MAX_CHARS)
        show(self._stdout_fd, Mark.ACTION, f"skill: {label}", end="\r\n")
        try:
            output = await self._load_mcp_skill(ref, file)
        except MCPSkillError as exc:
            output = f"Error: {exc}"
            show(
                self._stdout_fd, Mark.PROBLEM, one_line(output, _ERROR_MAX_CHARS),
                start="", end="\r\n",
            )
        except asyncio.CancelledError:
            self._llm.add_tool_output(call_id, INTERRUPTED_TOOL_OUTPUT)
            raise
        self._add_truncated_output(call_id, output, SKILL_TRUNCATION_HINT)

    async def _load_mcp_skill(self, ref: MCPSkillRef, file: str) -> str:
        assert self._mcp is not None
        mcp = self._mcp
        loaded = self._loaded_mcp_skills.get(ref)
        if file and loaded is not None:
            text = await self._thinking(mcp.read_skill_file(loaded, file))
            return render_mcp_skill_file(loaded, file, text)

        async def fetch(skill: MCPSkill) -> str | None:
            """The text to hand over, None when the user declines. What the
            user has viewed is not fetched again, so it is what is loaded."""
            viewed: list[str] = []

            async def view() -> str:
                viewed.append(await mcp.read_skill_file(skill))
                return viewed[0]

            if not await self._safeguard.approve_skill(skill, view):
                return None
            if viewed and not file:
                return viewed[0]
            return await self._thinking(mcp.read_skill_file(skill, file or SKILL_FILE))

        skill = await self._thinking(mcp.get_skill(ref))
        try:
            text = await fetch(skill)
        except MCPSkillMismatchError:
            # It may have changed right after its entry was fetched.
            skill = await self._thinking(mcp.get_skill(ref))
            text = await fetch(skill)
        if text is None:
            self._declines += 1
            return DECLINED_SKILL_OUTPUT
        self._loaded_mcp_skills[ref] = skill
        self._judge.record_mcp_skill(ref.name)
        if file:
            return render_mcp_skill_file(skill, file, text)
        return render_mcp_skill(skill, text)

    def _add_truncated_output(self, call_id: str, output: str, hint: str) -> None:
        shown = _truncate_middle(output, self._tool_output_max_chars)
        if shown != output:
            shown += _truncation_note(output, hint)
        self._llm.add_tool_output(call_id, shown)

    async def _run_mcp_call(self, call_id: str, params: MCPToolParams) -> None:
        """Call an MCP tool and record its result (docs/MCP.md §4).

        No mark / settle wait: an MCP call produces no terminal output.
        The call is shown on screen so it stays as visible as a command,
        and a failure comes back as text for the LLM rather than an
        abort."""
        if self._mcp is None:
            self._llm.add_tool_output(
                call_id, f"Error: no MCP server is available for {params.name}",
            )
            return

        self._judge.record_mcp_call(params.name, params.arguments)
        show(
            self._stdout_fd, Mark.ACTION, f"mcp: {_mcp_label(params.name)}",
            end="\r\n",
        )
        try:
            output = await self._thinking(
                self._mcp.call(params.name, params.arguments),
            )
        except asyncio.CancelledError:
            self._llm.add_tool_output(call_id, INTERRUPTED_TOOL_OUTPUT)
            raise
        self._add_truncated_output(call_id, output, MCP_TRUNCATION_HINT)
