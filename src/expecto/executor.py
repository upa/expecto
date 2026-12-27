from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from expecto.io_relay import IORelay
    from expecto.judge import Judge
    from expecto.llm_client import LLMClient, ParsedToolCall
    from expecto.mcp_client import MCPManager, MCPSkill, MCPSkillRef
    from expecto.safeguard import Safeguard
    from expecto.screen_buffer import ScreenBuffer, ScreenMark
    from expecto.skills import Skill

from expecto.fdio import write_all
from expecto.keys import parse_key_units
from expecto.llm_client import (
    LoadSkillParams,
    MCPToolParams,
    RunCommandParams,
    SendKeysParams,
    WaitParams,
)
from expecto.markdown import MarkdownRenderer
from expecto.mcp_client import (
    TOOL_NAME_PREFIX,
    MCPSkillError,
    MCPSkillMismatchError,
)
from expecto.safeguard import Decision, check_command
from expecto.settle import SettleResult, ShellState, wait_finish, wait_settle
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

DECLINED_KEYS_OUTPUT = (
    "The keys were not typed: the user declined them. The terminal is as it "
    "was before. Take a different approach, or stop calling tools and explain "
    "why the goal cannot be achieved without them."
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

# Ctrl-E, a space, and Ctrl-U (docs/Execution.md §3).
_CLEAR_LINE = b"\x05 \x15"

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
    head = text[:head_end].rstrip("\n")
    return f"{head}\n[... {omitted} chars truncated ...]\n{text[tail_start:]}"


class _InterruptedToolError(asyncio.CancelledError):
    """Ctrl-C during a tool call, with the output to record for the call."""


class _StreamingFinal:
    """Streams the final response text to the outer tty as it arrives,
    between two horizontal rules. Created per step.

    The first delta erases the spinner: the cursor was saved right before
    it was drawn."""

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
        llm_client: LLMClient,
        screen_buffer: ScreenBuffer,
        write_to_pty: Callable[[bytes], None],
        stdout_fd: int,
        relay: IORelay,
        safeguard: Safeguard,
        judge: Judge,
        settle_ms: int,
        settle_timeout_ms: int,
        new_output_max_chars: int,
        mcp: MCPManager | None,
        skills: list[Skill],
        type_interval_ms: float,
        tool_output_max_chars: int,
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
        self._skills: dict[str, Skill] = {s.name: s for s in skills}
        # The skills loaded from MCP servers. Their other files are read as
        # these entries describe them, not as the server does by then.
        self._loaded_mcp_skills: dict[MCPSkillRef, MCPSkill] = {}
        self._type_interval_ms = type_interval_ms
        self._tool_output_max_chars = tool_output_max_chars

        # Where the previous execution ended.
        self._last_mark: ScreenMark | None = None
        # The terminal as the LLM last saw it.
        self._seen_mark: ScreenMark = screen_buffer.mark()
        # Whether this execution still owes the terminal a prompt nudge
        # (see _nudge_prompt).
        self._nudge_pending: bool = False
        # Whether this execution has typed anything.
        self._typed: bool = False
        # How many times in a row the user has declined something.
        self._declines: int = 0

    async def _thinking(
        self, awaitable: Awaitable[T], stream: _StreamingFinal | None = None,
    ) -> T:
        """Await with a spinner shown and pty reading paused, so that child
        output cannot corrupt it. A streaming final display that has started
        replaces the spinner."""
        with self._relay.pty_held():
            async with spinner(
                self._stdout_fd, lambda: stream is not None and stream.started,
            ):
                return await awaitable

    async def execute(self, query: str) -> None:
        """Run one execution (the LLM command-execute-observe loop) on the
        session-long conversation held by the LLM client. Runs as the
        relay's execution task; user Ctrl-C arrives as task cancellation."""
        fd = self._stdout_fd
        stream = _StreamingFinal(fd)
        answered = False
        self._nudge_pending = True
        self._typed = False
        self._declines = 0
        self._judge.record_goal(query)
        try:
            # Let any output still in flight settle, so the LLM sees a
            # stable screen. Nothing is written to the pty here.
            await wait_settle(
                self._relay.output_seen, self._settle_ms, self._settle_timeout_ms,
            )
            step = self._llm.start_query(
                query,
                screen_text=self._cap_tail(self._screen.get_text()),
                new_output=self._new_output_since_last(),
                on_delta=stream.on_delta,
            )
            self._seen_mark = self._screen.mark()
            while True:
                result = await self._thinking(step, stream)
                if not result.tool_calls:
                    if not stream.started:
                        stream.on_delta(result.final_text or "")
                    if not stream.started:
                        show(
                            fd, Mark.PROBLEM, "Error: empty response from the LLM",
                            start=fresh_line(fd),
                        )
                    # What was declined may have been the answer to a
                    # question that is still open.
                    answered = stream.started and not self._declines
                    stream.close()
                    return
                # Text alongside tool calls (the model narrating before a
                # call) has already been streamed; end the open message.
                stream.close()

                pending = list(result.tool_calls)
                try:
                    while pending:
                        await self._run_tool_call(pending.pop(0))
                        if self._declines >= MAX_DECLINES:
                            self._answer_all(pending, DECLINED_TOOL_OUTPUT)
                            show(
                                fd, Mark.NOTICE,
                                f"stopped: declined {MAX_DECLINES} times",
                                start=fresh_line(fd),
                            )
                            return
                except asyncio.CancelledError:
                    self._answer_all(pending, INTERRUPTED_TOOL_OUTPUT)
                    raise
                stream = _StreamingFinal(fd)
                step = self._llm.step(on_delta=stream.on_delta)
        except asyncio.CancelledError:
            stream.interrupt()
            # The child's echo of the Ctrl-C sent below goes to its own line.
            show(
                fd, Mark.NOTICE, "interrupted",
                start=fresh_line(fd), end="\r\n" if self._typed else "",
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
                self.restore_prompt(answered)
            self._last_mark = self._screen.mark()
            self._llm.finish_query()

    async def _nudge_prompt(self) -> None:
        """Give the shell a fresh prompt before the first command of this
        execution is typed (docs/Execution.md §3)."""
        if not self._nudge_pending:
            return
        self._nudge_pending = False
        self._screen.shell_state = ShellState.INIT
        self._press_enter()
        await self._wait_finish()

    def restore_prompt(self, answered: bool = False) -> None:
        """Leave the user at a fresh prompt, unless Enter could answer a
        question or reach a program (docs/Execution.md §3). answered: the
        execution ended with a final answer and leaves no question open."""
        state = self._screen.shell_state
        at_prompt = state is ShellState.READY or (
            answered and self._typed and state is ShellState.INIT
        )
        if at_prompt and not self._screen.full_screen:
            self._press_enter()
        else:
            write_all(self._stdout_fd, fresh_line(self._stdout_fd).encode())

    def _press_enter(self) -> None:
        """Have the shell show a new prompt, without running text left on
        its command line."""
        if self._screen.input_pending:
            # The shell redraws the line it clears, relative to the cursor;
            # keep that away from the text expecto has drawn.
            write_all(self._stdout_fd, b"\r\n")
            self._write_to_pty(_CLEAR_LINE)
        self._write_to_pty(b"\n")

    def _new_output_since_last(self) -> str | None:
        """Terminal output produced since the previous execution ended
        (the user's manual activity between queries)."""
        if self._last_mark is None:
            return None
        text = self._screen.get_text_since(self._last_mark)
        return self._cap_tail(text) if text.strip() else None

    def _cap_tail(self, text: str) -> str:
        """Cap terminal context at new_output_max_chars, keeping the tail
        (the most recent output, closest to the query)."""
        excess = len(text) - self._new_output_max_chars
        if excess <= 0:
            return text
        return f"[... earlier output truncated ...]\n{text[excess:]}"

    def _answer_all(self, calls: list[ParsedToolCall], output: str) -> None:
        for call in calls:
            self._llm.add_tool_output(call.call_id, output)

    async def _run_tool_call(self, call: ParsedToolCall) -> None:
        """Execute one tool call and record its output, also when it is
        interrupted: the conversation never carries an unanswered call."""
        try:
            output = await self._tool_output(call)
        except asyncio.CancelledError as exc:
            interrupted = isinstance(exc, _InterruptedToolError)
            output = exc.args[0] if interrupted else INTERRUPTED_TOOL_OUTPUT
            self._llm.add_tool_output(call.call_id, output)
            raise
        self._llm.add_tool_output(call.call_id, output)

    async def _tool_output(self, call: ParsedToolCall) -> str:
        match call.params:
            case None:
                return f"Error: {call.error}"
            case LoadSkillParams(name=name, file=file):
                if self._mcp and (ref := self._mcp.find_skill(name)):
                    return await self._load_mcp_skill(self._mcp, ref, file)
                return self._load_skill(name, file)
            case MCPToolParams(name=name, arguments=arguments):
                return await self._call_mcp_tool(name, arguments)
            case RunCommandParams(command=command):
                return await self._run_command(command)
            case WaitParams():
                seen = self._seen_mark
                return await self._observe(
                    self._wait_finish(typed=False), lambda: self._output_since(seen),
                    interrupted="The user interrupted the task.",
                )
            case SendKeysParams(keys=keys):
                return await self._send_keys(keys)

    async def _run_command(self, command: str) -> str:
        """Have the command approved, then type it."""
        error = check_command(command)
        if error is not None:
            return f"Error: {error}"
        if not await self._approve(command):
            return DECLINED_TOOL_OUTPUT
        self._typed = True
        mark = self._screen.mark()
        return await self._observe(
            self._type_command(command), lambda: self._output_since(mark),
            interrupted="The user interrupted the task: Ctrl-C was sent to the terminal.",
        )

    async def _approve(self, text: str, keys: list[bytes] | None = None) -> bool:
        """Have a command, or keys, approved, and leave the cursor where
        they are to be typed."""
        try:
            decision = await self._safeguard.approve(text, keys)
            if decision is Decision.DECLINE:
                self._declines += 1
                self._judge.record_outcome("declined by the user")
                return False
            if decision is Decision.RUN and not self._nudge_pending:
                # Only the user's screen moves to a new line. A newline for
                # the child, as in _nudge_prompt, could confirm something:
                # it may be waiting at a prompt such as "[confirm]". The
                # column has to stay the child's, because a shell redraws
                # its command line relative to it.
                col = self._screen.get_cursor_col()
                move = f"\x1b[{col}C" if col else ""
                write_all(self._stdout_fd, f"\r\n{move}".encode())
            await self._nudge_prompt()
        except asyncio.CancelledError:
            self._judge.record_outcome("interrupted by the user before it was typed")
            raise
        self._declines = 0
        return True

    async def _observe(
        self,
        finishing: Awaitable[SettleResult],
        render: Callable[[], str],
        interrupted: str,
    ) -> str:
        """The tool output rendered from the terminal once the command has
        finished, or when the user interrupts it."""
        try:
            result = await finishing
        except asyncio.CancelledError:
            raise _InterruptedToolError(f"{render()}\n[Note] {interrupted}") from None
        output = render()
        if result is SettleResult.UNFINISHED:
            output += UNFINISHED_NOTE
        self._seen_mark = self._screen.mark()
        return output

    async def _type_command(self, command: str) -> SettleResult:
        """The echo is shown in expecto's color, which the relay resets
        after the echoed Enter."""
        write_all(self._stdout_fd, sgr().encode())
        self._relay.arm_sgr_reset_at_newline()
        # What runs now may be a program that reports nothing, such as ssh
        # to a network device.
        self._screen.shell_state = ShellState.INIT
        try:
            return await self._type_reviewed(
                [char.encode() for char in command] + [b"\n"],
            )
        finally:
            self._relay.flush_sgr_reset()

    async def _type_reviewed(self, units: list[bytes]) -> SettleResult:
        """Type what was reviewed, and tell the judge what became of it."""
        try:
            result = await self._type(units)
        except asyncio.CancelledError:
            self._judge.record_outcome("interrupted by the user")
            raise
        unfinished = result is SettleResult.UNFINISHED
        self._judge.record_outcome("typed, not finished yet" if unfinished else "typed")
        return result

    async def _send_keys(self, keys: str) -> str:
        # The LLM is driving the terminal itself now; a later newline
        # would land inside whatever it is operating.
        self._nudge_pending = False
        try:
            units = parse_key_units(keys)
        except ValueError as exc:
            return f"Error: {exc}"
        if self._safeguard.needs_review(units):
            if not await self._approve(keys, units):
                return DECLINED_KEYS_OUTPUT
            typing = self._type_reviewed(units)
        else:
            self._judge.record_send_keys(keys)
            typing = self._type(units)
        self._typed = True
        return await self._observe(
            typing, self._visible_screen,
            interrupted="The task was interrupted by the user. "
            "Ctrl-C was sent to the terminal.",
        )

    async def _type(self, units: list[bytes]) -> SettleResult:
        """Type characters or keys and wait for what they start to finish.
        They go one at a time, so that the relay can draw the echo in
        between, unless type_interval_ms is negative."""
        if units and self._type_interval_ms < 0:
            units = [b"".join(units)]
        for unit in units[:-1]:
            self._write_to_pty(unit)
            await asyncio.sleep(self._type_interval_ms / 1000)
        if units:
            if self._screen.shell_state is ShellState.READY:
                # That was the state before these keys.
                self._screen.shell_state = ShellState.INIT
            self._write_to_pty(units[-1])
        return await self._wait_finish()

    async def _wait_finish(self, typed: bool = True) -> SettleResult:
        return await wait_finish(
            self._relay.output_seen, self._screen,
            self._settle_ms, self._settle_timeout_ms, typed,
        )

    def _output_since(self, mark: ScreenMark) -> str:
        shown, note = self._truncate(
            self._screen.get_text_since(mark), COMMAND_TRUNCATION_HINT,
        )
        return f"## Terminal Output\n```\n{shown}\n```{note}"

    def _visible_screen(self) -> str:
        """The visible screen plus the cursor, since keys usually drive a
        stateful screen (an editor, a pager, a prompt) where position
        matters more than a diff."""
        shown, note = self._truncate(self._screen.get_visible_text())
        row, col = self._screen.get_cursor()
        return (
            f"## Terminal Screen\n```\n{shown}\n```\n"
            f"[Cursor] row {row + 1}, column {col + 1}{note}"
        )

    def _truncate(self, text: str, hint: str = "") -> tuple[str, str]:
        """The text cut to tool_output_max_chars, and the note that says so,
        empty when nothing was cut."""
        shown = _truncate_middle(text, self._tool_output_max_chars)
        if shown == text:
            return text, ""
        lines = text.count("\n") + 1
        note = (
            f"\n[Note] The output was truncated: {lines} lines, {len(text)} chars "
            "in total; only the beginning and the end are shown."
        )
        return shown, f"{note} {hint}" if hint else note

    def _load_skill(self, name: str, file: str) -> str:
        """One of the user's skills, or a file bundled with it
        (docs/Skills.md)."""
        skill = self._skills.get(name)
        if skill is None:
            from_mcp = self._mcp.skills if self._mcp is not None else []
            names = sorted([*self._skills, *(s.name for s in from_mcp)])
            available = ", ".join(names) or "(none)"
            return f"Error: unknown skill: {name}. Available skills: {available}"

        self._show_action(f"skill: {name}/{file}" if file else f"skill: {name}")
        if not file:
            return render_skill(skill)
        try:
            return render_skill_file(skill, file)
        except (OSError, ValueError) as exc:
            bundled = ", ".join(skill.files) or "(none)"
            return (
                f"Error: cannot read {file!r} from skill {name}: {exc}. "
                f"Files bundled with this skill: {bundled}"
            )

    async def _load_mcp_skill(
        self, mcp: MCPManager, ref: MCPSkillRef, file: str,
    ) -> str:
        """A skill from an MCP server, or another of its files, if the user
        allows it (docs/Skills.md §3)."""
        if file == SKILL_FILE:
            file = ""
        label = one_line(f"{ref.name}/{file}" if file else ref.name, _LABEL_MAX_CHARS)
        self._show_action(f"skill: {label}")
        try:
            output = await self._fetch_mcp_skill(mcp, ref, file)
        except MCPSkillError as exc:
            output = f"Error: {exc}"
            show(
                self._stdout_fd, Mark.PROBLEM, one_line(output, _ERROR_MAX_CHARS),
                start="", end="\r\n",
            )
        return "".join(self._truncate(output, SKILL_TRUNCATION_HINT))

    async def _fetch_mcp_skill(
        self, mcp: MCPManager, ref: MCPSkillRef, file: str,
    ) -> str:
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

    async def _call_mcp_tool(self, name: str, arguments: dict[str, object]) -> str:
        if self._mcp is None:
            return f"Error: no MCP server is available for {name}"
        self._judge.record_mcp_call(name, arguments)
        # "mcp__SERVER__tool" is shown as "SERVER.tool".
        label = name.removeprefix(f"{TOOL_NAME_PREFIX}__").replace("__", ".", 1)
        self._show_action(f"mcp: {label}")
        output = await self._thinking(self._mcp.call(name, arguments))
        return "".join(self._truncate(output, MCP_TRUNCATION_HINT))

    def _show_action(self, text: str) -> None:
        show(self._stdout_fd, Mark.ACTION, text, end="\r\n")
