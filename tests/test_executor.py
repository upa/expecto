from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from expecto import safeguard as safeguard_module
from expecto.config import ConfirmLevel
from expecto.dangerous import DangerousCommandMatcher
from expecto.executor import (
    DECLINED_SKILL_OUTPUT,
    INTERRUPTED_TOOL_OUTPUT,
    SKILL_TRUNCATION_HINT,
    COMMAND_TRUNCATION_HINT,
    MCP_TRUNCATION_HINT,
    Executor,
    _truncate_middle,
)
from expecto.input_router import InputRouter
from expecto.io_relay import IORelay
from expecto.judge import CommandReview, Judge, RiskLevel
from expecto.llm_client import (
    LLMClient,
    LoadSkillParams,
    MCPToolParams,
    ParsedToolCall,
    RunCommandParams,
    SendKeysParams,
    StepResult,
    WaitParams,
)
from expecto.mcp_client import MCPManager
from expecto.safeguard import ApprovalStore, Safeguard
from expecto.screen_buffer import ScreenBuffer
from expecto.skills import Skill
from tests.mcp_inprocess import InProcessManager, SkillServer, skill_md

HOTKEY = bytes([0x1F])
ENTER = bytes([0x0D])

MakeHarness = Callable[..., Coroutine[object, object, "Harness"]]


def _cmd_result(step: int, command: str) -> StepResult:
    return StepResult(
        tool_calls=[
            ParsedToolCall(
                call_id=f"call_{step}",
                name="run_command",
                params=RunCommandParams(command=command),
            ),
        ],
        final_text=None,
    )


def _keys_result(step: int, keys: str) -> StepResult:
    return StepResult(
        tool_calls=[
            ParsedToolCall(
                call_id=f"call_{step}",
                name="send_keys",
                params=SendKeysParams(keys=keys),
            ),
        ],
        final_text=None,
    )


def _wait_result(step: int) -> StepResult:
    return StepResult(
        tool_calls=[
            ParsedToolCall(call_id=f"call_{step}", name="wait", params=WaitParams()),
        ],
        final_text=None,
    )


def _final_result(text: str) -> StepResult:
    return StepResult(tool_calls=[], final_text=text)


def _mcp_result(step: int, name: str, **arguments: object) -> StepResult:
    return StepResult(
        tool_calls=[
            ParsedToolCall(
                call_id=f"call_{step}",
                name=name,
                params=MCPToolParams(name=name, arguments=arguments),
            ),
        ],
        final_text=None,
    )


def _skill_result(step: int, name: str, file: str = "") -> StepResult:
    return StepResult(
        tool_calls=[
            ParsedToolCall(
                call_id=f"call_{step}",
                name="load_skill",
                params=LoadSkillParams(name=name, file=file),
            ),
        ],
        final_text=None,
    )


class FakeMCP(MCPManager):
    """MCP servers with a canned answer to every call."""

    def __init__(self, output: str = "mcp result", delay: float = 0.0) -> None:
        super().__init__()
        self._output = output
        self._delay = delay
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call(self, qualified_name: str, arguments: dict[str, object]) -> str:
        self.calls.append((qualified_name, arguments))
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._output


class FakeJudge(Judge):
    """Answers every review with the next of the given risks (the last one
    repeats) and records the events."""

    def __init__(self, *risks: RiskLevel, delay: float = 0.0) -> None:
        self._risks: list[RiskLevel] = list(risks) or ["readonly"]
        self._delay = delay
        self.reviews: list[tuple[str, str]] = []
        self.events: list[str] = []

    async def review(
        self, text: str, terminal_line: str, *, keys: bool = False,
    ) -> CommandReview:
        self.reviews.append((f"keys: {text}" if keys else text, terminal_line))
        if self._delay:
            await asyncio.sleep(self._delay)
        risk = self._risks[0]
        if len(self._risks) > 1:
            self._risks.pop(0)
        return CommandReview(risk=risk, reason="test reason")

    def record_goal(self, goal: str) -> None:
        self.events.append(f"goal {goal}")

    def record_outcome(self, status: str) -> None:
        self.events.append(f"previous {status}")

    def record_send_keys(self, keys: str) -> None:
        self.events.append(f"send_keys {keys}")

    def record_mcp_call(self, name: str, arguments: dict[str, object]) -> None:
        self.events.append(f"{name} {arguments}")

    def record_mcp_skill(self, name: str) -> None:
        self.events.append(f"load_skill {name}")


class FakeLLMClient(LLMClient):
    """Serves canned StepResults and records queries and tool outputs."""

    def __init__(self, results: list[StepResult] | None = None) -> None:
        self._results = results or []
        self._write_output: Callable[[bytes], None] | None = None
        self.step_count = 0
        self.finish_calls = 0
        self.queries: list[str] = []
        self.screen_texts: list[str] = []
        self.new_outputs: list[str | None] = []
        self.tool_outputs: list[tuple[str, str]] = []
        # What the fake child will emit for the next tool call.
        self.pending_output: bytes | None = None

    @property
    def last_screen_text(self) -> str | None:
        return self.screen_texts[-1] if self.screen_texts else None

    @property
    def last_new_output(self) -> str | None:
        return self.new_outputs[-1] if self.new_outputs else None

    def set_output_sink(self, write: Callable[[bytes], None]) -> None:
        """Wire the fake to the harness (kept for tests that write to the
        child directly)."""
        self._write_output = write

    async def start_query(
        self,
        query: str,
        *,
        screen_text: str,
        new_output: str | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> StepResult:
        self.queries.append(query)
        self.screen_texts.append(screen_text)
        self.new_outputs.append(new_output)
        return await self.step(on_delta=on_delta)

    def add_tool_output(self, call_id: str, output: str) -> None:
        self.tool_outputs.append((call_id, output))

    async def step(
        self, on_delta: Callable[[str], None] | None = None,
    ) -> StepResult:
        result = self._results[self.step_count]
        self.step_count += 1
        if result.tool_calls:
            # Queued, not written: a real child produces its output only
            # once the command reaches the pty, which is what the harness
            # replays (see make_harness).
            self.pending_output = f"output from step {self.step_count}\n".encode()
        return result

    def finish_query(self) -> None:
        self.finish_calls += 1


class FixedOutputLLM(FakeLLMClient):
    """Like FakeLLMClient, but the child answers every tool call with
    the same given output."""

    def __init__(self, results: list[StepResult], output: bytes) -> None:
        super().__init__(results)
        self._output = output

    async def step(
        self, on_delta: Callable[[str], None] | None = None,
    ) -> StepResult:
        result = await super().step(on_delta=on_delta)
        if result.tool_calls:
            self.pending_output = self._output
        return result


class StreamingFakeLLM(FakeLLMClient):
    """Delivers each result's text through on_delta in chunks before
    returning it, like the real streaming client."""

    def __init__(self, results: list[StepResult], chunks: list[list[str]]) -> None:
        super().__init__(results)
        self._chunks = chunks

    async def step(
        self, on_delta: Callable[[str], None] | None = None,
    ) -> StepResult:
        if on_delta is not None:
            for chunk in self._chunks[self.step_count]:
                on_delta(chunk)
        return await super().step(on_delta=on_delta)


@dataclass
class Harness:
    """A full session: Executor wired to a running IORelay, with a
    socketpair standing in for the pty master (expecto side / child side)
    and pipes for stdin and stdout."""

    relay: IORelay
    router: InputRouter
    run_task: asyncio.Task[None]
    expecto_sock: socket.socket
    child_sock: socket.socket
    stdin_w: int
    stdout_r: int
    pty_written: list[bytes]
    screen: ScreenBuffer
    collected: bytearray = field(default_factory=bytearray)
    exec_task: asyncio.Task[None] | None = None

    def start(self, query: str = "go") -> None:
        """Enter query mode via the hotkey and submit the query. Resets
        exec_task so wait_done() waits for this query's execution."""
        self.exec_task = None
        os.write(self.stdin_w, HOTKEY + query.encode() + ENTER)

    def user_types(self, data: bytes) -> None:
        os.write(self.stdin_w, data)

    def child_writes(self, data: bytes) -> None:
        self.child_sock.sendall(data)

    def output(self) -> bytes:
        while True:
            try:
                chunk = os.read(self.stdout_r, 4096)
            except BlockingIOError:
                break
            if not chunk:
                break
            self.collected.extend(chunk)
        return bytes(self.collected)

    async def wait_done(self, timeout: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self.exec_task is None:
            if loop.time() > deadline:
                raise TimeoutError("execution task never started")
            await asyncio.sleep(0.001)
        await asyncio.wait_for(
            asyncio.gather(self.exec_task, return_exceptions=True), timeout,
        )

    async def answer_prompts(self, marker: bytes, answers: list[bytes]) -> None:
        """Each time marker appears (again) on stdout, type the next answer."""
        for count, answer in enumerate(answers, start=1):
            await _until(lambda: self.output().count(marker) >= count)
            await asyncio.sleep(0.03)  # past the time in which keys are ignored
            self.user_types(answer)


async def _until(cond: Callable[[], bool], timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not cond():
        if loop.time() > deadline:
            raise TimeoutError("condition not met")
        await asyncio.sleep(0.005)


@pytest.fixture
async def make_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[MakeHarness]:
    monkeypatch.setattr(safeguard_module, "KEY_GUARD_S", 0.01)
    harnesses: list[Harness] = []
    fds: list[int] = []

    async def _make(
        fake_llm: FakeLLMClient,
        settle_ms: int = 10,
        settle_timeout_ms: int = 5000,
        judge: FakeJudge | None = None,
        confirm_level: ConfirmLevel = "unknown",
        confirm_delay_ms: int = 5000,
        screen: ScreenBuffer | None = None,
        new_output_max_chars: int = 20000,
        mcp: MCPManager | None = None,
        skills: list[Skill] | None = None,
        type_interval_ms: float = -1.0,
        tool_output_max_chars: int = 20480,
        prompts: bool = True,
    ) -> Harness:
        screen = screen if screen is not None else ScreenBuffer()
        expecto_sock, child_sock = socket.socketpair()
        stdin_r, stdin_w = os.pipe()
        stdout_r, stdout_w = os.pipe()
        os.set_blocking(stdout_r, False)
        fds.extend([stdin_r, stdin_w, stdout_r, stdout_w])
        pty_written: list[bytes] = []

        # on_submit closes over harness/relay/executor created below; all
        # exist before any stdin byte is processed.
        def on_submit(query: str) -> None:
            harness.exec_task = relay.start_execution(executor.execute(query))

        def write_to_pty(data: bytes) -> None:
            pty_written.append(data)
            screen.record_input(data)
            # A real child answers an injected command with its output and
            # a prompt; a bare newline only asks for a prompt.
            if data == b"\n":
                if prompts:
                    harness.child_writes(b"\r\n$ ")
                return
            if fake_llm.pending_output is None:
                return
            harness.child_writes(fake_llm.pending_output + b"$ ")
            fake_llm.pending_output = None

        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=on_submit,
            on_query_cancel=lambda: None,
        )
        relay = IORelay(input_router=router, screen_buffer=screen)
        judge = judge if judge is not None else FakeJudge()
        executor = Executor(
            llm_client=fake_llm,
            screen_buffer=screen,
            write_to_pty=write_to_pty,
            stdout_fd=stdout_w,
            relay=relay,
            safeguard=Safeguard(
                judge=judge,
                screen_buffer=screen,
                relay=relay,
                stdout_fd=stdout_w,
                approvals=ApprovalStore(str(tmp_path / "allowed_commands.txt")),
                confirm_level=confirm_level,
                confirm_delay_ms=confirm_delay_ms,
                dangerous_matcher=DangerousCommandMatcher.load(None)[0],
            ),
            judge=judge,
            settle_ms=settle_ms,
            settle_timeout_ms=settle_timeout_ms,
            new_output_max_chars=new_output_max_chars,
            mcp=mcp,
            skills=skills or [],
            type_interval_ms=type_interval_ms,
            tool_output_max_chars=tool_output_max_chars,
        )
        run_task = asyncio.create_task(
            relay.run(expecto_sock.fileno(), stdin_fd=stdin_r, stdout_fd=stdout_w),
        )
        await asyncio.sleep(0)
        harness = Harness(
            relay=relay,
            router=router,
            run_task=run_task,
            expecto_sock=expecto_sock,
            child_sock=child_sock,
            stdin_w=stdin_w,
            stdout_r=stdout_r,
            pty_written=pty_written,
            screen=screen,
        )
        fake_llm.set_output_sink(harness.child_writes)
        harnesses.append(harness)
        return harness

    yield _make

    for harness in harnesses:
        harness.relay.stop()
        await asyncio.gather(harness.run_task, return_exceptions=True)
        harness.child_sock.close()
        harness.expecto_sock.close()
    for fd in fds:
        with contextlib.suppress(OSError):
            os.close(fd)


RULE = ("─" * 80).encode()


def _framed(text: str) -> bytes:
    """A final answer as the terminal receives it."""
    return RULE + f"\r\n{text}\r\n".encode() + RULE


class TestExecution:
    async def test_done_immediately(self, make_harness: MakeHarness) -> None:
        """LLM returns done on first step — no tool call, just done message."""
        fake_llm = FakeLLMClient(results=[_final_result("task complete")])
        harness = await make_harness(fake_llm)
        harness.start("say hello")
        await harness.wait_done()

        assert harness.pty_written == []
        assert _framed("task complete") in harness.output()

    async def test_empty_final_text(self, make_harness: MakeHarness) -> None:
        """A final response with no text still shows an end marker."""
        fake_llm = FakeLLMClient(results=[_final_result("")])
        harness = await make_harness(fake_llm)
        harness.start("do something")
        await harness.wait_done()

        assert harness.pty_written == []
        assert "! Error: empty response from the LLM".encode() in harness.output()

    async def test_two_steps(self, make_harness: MakeHarness) -> None:
        """LLM calls run_command then returns done — settle wait between steps."""
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "ls"),
            _final_result("complete"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("list then finish")
        await harness.wait_done()

        assert harness.pty_written == [b"\n", b"ls\n", b"\n"]
        out = harness.output()
        assert _framed("complete") in out
        assert b"output from step 1" in out  # relayed to the user's screen

    async def test_send_keys_writes_parsed_bytes(self, make_harness: MakeHarness) -> None:
        """LLM calls send_keys with key notation; the decoded bytes reach
        the pty."""
        fake_llm = FakeLLMClient(results=[
            _keys_result(1, "q<C-c><Esc><CR>"),
            _final_result("stopped it"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("stop it")
        await harness.wait_done()

        assert harness.pty_written == [b"q\x03\x1b\r", b"\n"]  # no prompt nudge

    async def test_prompt_nudge_precedes_the_first_command_only(
        self, make_harness: MakeHarness,
    ) -> None:
        """The nudge newline is sent once, right before the first
        injected command — not at query start, and not again."""
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "ls"),
            _cmd_result(2, "pwd"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("look around")
        await harness.wait_done()

        assert harness.pty_written == [b"\n", b"ls\n", b"pwd\n", b"\n"]

    async def test_prompt_nudge_after_a_terminal_free_tool(
        self, make_harness: MakeHarness,
    ) -> None:
        """load_skill never touches the terminal, so the command that
        follows it still gets its prompt nudge."""
        skill = Skill(
            name="greet", description="Say hello", path="/skills/greet", body="hi",
        )
        fake_llm = FakeLLMClient(results=[
            _skill_result(1, "greet"),
            _cmd_result(2, "ls"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm, skills=[skill])
        harness.start("use the skill")
        await harness.wait_done()

        assert harness.pty_written == [b"\n", b"ls\n", b"\n"]

    async def test_no_prompt_nudge_once_send_keys_was_used(
        self, make_harness: MakeHarness,
    ) -> None:
        """After send_keys, the LLM is driving whatever the terminal is
        running; a later newline would land inside it, so it is
        skipped."""
        fake_llm = FakeLLMClient(results=[
            _keys_result(1, "<Esc>:q<CR>"),
            _cmd_result(2, "ls"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("quit then list")
        await harness.wait_done()

        assert harness.pty_written == [b"\x1b:q\r", b"ls\n", b"\n"]

    async def test_send_keys_result_is_screen_and_cursor(
        self, make_harness: MakeHarness,
    ) -> None:
        """The send_keys tool result carries the visible screen and the
        cursor position, not a diff."""
        screen = ScreenBuffer(rows=5, cols=40)
        screen.feed(b"editor line one\r\nline two")
        fake_llm = FakeLLMClient(results=[
            _keys_result(1, "<Down>"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm, screen=screen)
        harness.start("move down")
        await harness.wait_done()

        _, output = fake_llm.tool_outputs[0]
        assert "## Terminal Screen" in output
        assert "editor line one" in output
        # "output from step 1" arrived from the fake child before settle.
        assert "[Cursor] row " in output

    async def test_send_keys_invalid_notation_reports_error(
        self, make_harness: MakeHarness,
    ) -> None:
        """An unknown key token is reported as the tool result; nothing
        is written to the pty."""
        fake_llm = FakeLLMClient(results=[
            _keys_result(1, "<NoSuchKey>"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("press it")
        await harness.wait_done()

        assert harness.pty_written == []
        _, output = fake_llm.tool_outputs[0]
        assert output.startswith("Error:")
        assert "NoSuchKey" in output

    async def test_no_step_limit(self, make_harness: MakeHarness) -> None:
        """There is no step limit: a long run goes on to the final
        response without ever asking for continuation."""
        fake_llm = FakeLLMClient(results=[
            *[_cmd_result(i, f"cmd{i}") for i in range(1, 31)],
            _final_result("all done"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("keep going")
        await harness.wait_done(timeout=15)

        assert fake_llm.step_count == 31
        out = harness.output()
        assert b"(y/n)" not in out
        assert _framed("all done") in out

    async def test_ctrl_c_interrupt_during_settle(self, make_harness: MakeHarness) -> None:
        """User Ctrl-C during the settle wait cancels the execution task."""
        fake_llm = FakeLLMClient(results=[_cmd_result(1, "sleep 100")])
        harness = await make_harness(fake_llm, settle_ms=200, settle_timeout_ms=30000)
        harness.start("run forever")
        await _until(lambda: b"sleep 100\n" in harness.pty_written)
        harness.user_types(b"\x03")
        await harness.wait_done()

        assert fake_llm.step_count == 1
        assert "● \x1b[90minterrupted".encode() in harness.output()

    async def test_ctrl_c_during_llm_call(self, make_harness: MakeHarness) -> None:
        """Ctrl-C while the LLM call is in flight cancels the request
        itself; no command reaches the pty."""

        class BlockingLLM(FakeLLMClient):
            def __init__(self) -> None:
                super().__init__()
                self.entered = asyncio.Event()
                self.was_cancelled = False

            async def step(
                self, on_delta: Callable[[str], None] | None = None,
            ) -> StepResult:
                self.step_count += 1
                self.entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.was_cancelled = True
                    raise
                raise AssertionError("unreachable")

        fake_llm = BlockingLLM()
        harness = await make_harness(fake_llm)
        harness.start("run something")
        await asyncio.wait_for(fake_llm.entered.wait(), timeout=5)
        harness.user_types(b"\x03")
        await harness.wait_done()

        assert harness.pty_written == []
        assert fake_llm.was_cancelled  # the in-flight call was truly cancelled
        assert "● \x1b[90minterrupted".encode() in harness.output()

    async def test_thinking_indicator(self, make_harness: MakeHarness) -> None:
        """The spinner's first frame is shown while the LLM call is in flight."""
        fake_llm = FakeLLMClient(results=[_final_result("done")])
        harness = await make_harness(fake_llm)
        harness.start("test")
        await harness.wait_done()

        assert "\x1b7\x1b[90m⠋\x1b[0m".encode() in harness.output()

    async def test_multiline_explanation_uses_crlf(self, make_harness: MakeHarness) -> None:
        """Newlines in the final explanation are written as CRLF (raw mode has no ONLCR)."""
        fake_llm = FakeLLMClient(results=[
            _final_result("Summary:\n- item one\n- item two"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("summarize")
        await harness.wait_done()

        out = harness.output()
        assert b"Summary:\r\n- item one\r\n- item two" in out

    async def test_tool_output_recorded_on_conversation(self, make_harness: MakeHarness) -> None:
        """The query starts the conversation and each tool call's result is
        recorded before the follow-up step."""
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "ls"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm)
        harness.screen.feed(b"$ ")
        harness.start("test history")
        await harness.wait_done()

        assert fake_llm.step_count == 2
        assert fake_llm.queries == ["test history"]
        assert len(fake_llm.tool_outputs) == 1
        call_id, output = fake_llm.tool_outputs[0]
        assert call_id == "call_1"
        assert "Terminal Output" in output
        assert "output from step 1" in output

    async def test_tool_output_excludes_past_output(self, make_harness: MakeHarness) -> None:
        """Tool results contain only output produced by the executed command."""
        screen = ScreenBuffer()
        screen.feed(b"previous command output\r\nuser@host:~$ ")
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "echo hi"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm, screen=screen)
        harness.start("say hi")
        await harness.wait_done()

        _, output = fake_llm.tool_outputs[0]
        assert "output from step 1" in output
        assert "previous command output" not in output

    async def test_command_echo_colored_gray(self, make_harness: MakeHarness) -> None:
        """The echoed command is bracketed in gray; reset follows the first newline."""
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "ls"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm)
        harness.screen.feed(b"$ ")
        harness.start("list files")
        await harness.wait_done()

        out = harness.output()
        # Gray starts right after the prompt...
        assert b"\r\n$ \x1b[90m" in out
        # ...and the reset comes right after the first relayed newline.
        assert b"output from step 1\n\x1b[0m" in out

    async def test_echo_color_reset_without_newline(self, make_harness: MakeHarness) -> None:
        """The gray is reset even when no newline arrives before settle."""

        class NoNewlineLLM(FakeLLMClient):
            async def step(
                self, on_delta: Callable[[str], None] | None = None,
            ) -> StepResult:
                result = self._results[self.step_count]
                self.step_count += 1
                if result.tool_calls:
                    self.pending_output = b"partial echo"
                return result

        fake_llm = NoNewlineLLM(results=[
            _cmd_result(1, "ls"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("list files")
        await harness.wait_done()

        assert b"partial echo$ \x1b[0m" in harness.output()

    async def test_invalid_tool_call_returns_error(self, make_harness: MakeHarness) -> None:
        """A tool call with invalid params sends an error output back, no pty write."""
        fake_llm = FakeLLMClient(results=[
            StepResult(
                tool_calls=[
                    ParsedToolCall(
                        call_id="call_1",
                        name="run_command",
                        params=None,
                        error="invalid arguments: boom",
                    ),
                ],
                final_text=None,
            ),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm)
        harness.start("do something")
        await harness.wait_done()

        assert harness.pty_written == []

        call_id, output = fake_llm.tool_outputs[0]
        assert call_id == "call_1"
        assert output.startswith("Error:")

    async def test_unsettled_note_in_tool_output(self, make_harness: MakeHarness) -> None:
        """When output keeps flowing past settle_timeout_ms, the tool output carries a note."""
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "long-running"),
            _final_result("done"),
        ])
        harness = await make_harness(fake_llm, settle_ms=500, settle_timeout_ms=50)
        stop = asyncio.Event()

        async def keep_writing() -> None:
            while not stop.is_set():
                harness.child_writes(b"tick\r\n")
                await asyncio.sleep(0.005)

        writer = asyncio.create_task(keep_writing())
        try:
            harness.start("run something long")
            await harness.wait_done(timeout=10)
        finally:
            stop.set()
            await writer

        _, output = fake_llm.tool_outputs[0]
        assert "Terminal Output" in output
        assert "[Note] The command does not appear to have finished" in output

    async def test_screen_text_capped_at_new_output_max_chars(
        self, make_harness: MakeHarness,
    ) -> None:
        """The screen text passed to the LLM is tail-capped at
        new_output_max_chars, with a truncation note."""
        screen = ScreenBuffer(rows=3, cols=40, scrollback_lines=50)
        for i in range(20):
            screen.feed(f"line {i}\r\n".encode())
        fake_llm = FakeLLMClient(results=[_final_result("done")])
        harness = await make_harness(
            fake_llm, new_output_max_chars=30, screen=screen,
        )
        harness.start("where am i")
        await harness.wait_done()

        assert fake_llm.last_screen_text is not None
        assert fake_llm.last_screen_text.startswith(
            "[... earlier output truncated ...]\n",
        )
        head, _, tail = fake_llm.last_screen_text.partition("\n")
        assert len(tail) == 30
        assert tail.endswith("line 19")
        assert "line 0\n" not in fake_llm.last_screen_text

    async def test_short_screen_text_not_truncated(
        self, make_harness: MakeHarness,
    ) -> None:
        screen = ScreenBuffer(rows=3, cols=40, scrollback_lines=50)
        screen.feed(b"hello\r\n$ ")
        fake_llm = FakeLLMClient(results=[_final_result("done")])
        harness = await make_harness(fake_llm, screen=screen)
        harness.start("where am i")
        await harness.wait_done()

        assert fake_llm.last_screen_text is not None
        assert "hello" in fake_llm.last_screen_text
        assert "truncated" not in fake_llm.last_screen_text


def _contains_run(items: list[bytes], run: list[bytes]) -> bool:
    return any(
        items[i:i + len(run)] == run for i in range(len(items) - len(run) + 1)
    )


class TestTypingInterval:
    async def test_disabled_writes_the_command_at_once(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[_cmd_result(1, "ls"), _final_result("ok")])
        harness = await make_harness(fake_llm, type_interval_ms=-1)
        harness.start()
        await harness.wait_done()
        assert b"ls\n" in harness.pty_written

    async def test_zero_types_the_command_one_char_at_a_time(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[_cmd_result(1, "ls"), _final_result("ok")])
        harness = await make_harness(fake_llm, type_interval_ms=0)
        harness.start()
        await harness.wait_done()
        assert _contains_run(harness.pty_written, [b"l", b"s", b"\n"])
        assert b"ls\n" not in harness.pty_written

    async def test_send_keys_types_whole_keys(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(
            results=[_keys_result(1, "i<Esc>:w<CR>"), _final_result("ok")],
        )
        harness = await make_harness(fake_llm, type_interval_ms=0)
        harness.start()
        await harness.wait_done()
        assert _contains_run(
            harness.pty_written, [b"i", b"\x1b", b":", b"w", b"\r"],
        )

    async def test_interval_spaces_the_keys(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(
            results=[_keys_result(1, "abcde"), _final_result("ok")],
        )
        harness = await make_harness(fake_llm, type_interval_ms=30)
        loop = asyncio.get_running_loop()
        start = loop.time()
        harness.start()
        await _until(lambda: b"e" in harness.pty_written)
        # Four gaps between five keys.
        assert loop.time() - start >= 0.12
        await harness.wait_done()

    async def test_ctrl_c_while_typing_stops_typing(
        self, make_harness: MakeHarness,
    ) -> None:
        """Ctrl-C mid-typing stops the remaining keys; those already typed
        stay, and the call still gets exactly one output."""
        command = "x" * 200
        fake_llm = FakeLLMClient(results=[_cmd_result(1, command)])
        harness = await make_harness(
            fake_llm, settle_ms=200, settle_timeout_ms=30000, type_interval_ms=20,
        )
        harness.start()
        await _until(lambda: harness.pty_written.count(b"x") >= 2)
        harness.user_types(b"\x03")
        await harness.wait_done()

        assert "● \x1b[90minterrupted".encode() in harness.output()
        typed = harness.pty_written.count(b"x")
        assert 2 <= typed < len(command)
        assert len(fake_llm.tool_outputs) == 1
        call_id, output = fake_llm.tool_outputs[0]
        assert call_id == "call_1"
        assert "[Note] The user interrupted the task" in output


class SlowLLM(StreamingFakeLLM):
    """Waits before answering, so the spinner gets to turn."""

    def __init__(
        self, results: list[StepResult], chunks: list[list[str]], delay: float,
    ) -> None:
        super().__init__(results, chunks)
        self._delay = delay

    async def step(
        self, on_delta: Callable[[str], None] | None = None,
    ) -> StepResult:
        await asyncio.sleep(self._delay)
        return await super().step(on_delta=on_delta)


class TestSpinner:
    async def test_spinner_cycles_through_its_frames(
        self, make_harness: MakeHarness,
    ) -> None:
        """Each frame is redrawn at the saved cursor position."""
        fake_llm = SlowLLM([_final_result("done")], [[]], delay=1.2)
        harness = await make_harness(fake_llm)
        harness.start("test")
        await harness.wait_done()

        out = harness.output()
        assert "\x1b7\x1b[90m⠋\x1b[0m".encode() in out
        for char in "⠙⠸⢰⣠⣄⡆⠇⠋":
            assert f"\x1b8\x1b[90m{char}\x1b[0m".encode() in out

    async def test_spinner_stops_once_streaming_starts(
        self, make_harness: MakeHarness,
    ) -> None:
        """After the first delta the spinner never draws over the
        streamed text, even while the call is still in flight."""

        class StreamThenWait(FakeLLMClient):
            async def step(
                self, on_delta: Callable[[str], None] | None = None,
            ) -> StepResult:
                assert on_delta is not None
                on_delta("Hello")
                await asyncio.sleep(0.4)
                return await super().step(on_delta=on_delta)

        fake_llm = StreamThenWait(results=[_final_result("Hello")])
        harness = await make_harness(fake_llm)
        harness.start("greet")
        await harness.wait_done()

        out = harness.output()
        streamed_at = out.index(b"\r\nHello")
        assert b"\x1b8\x1b[90m" not in out[streamed_at:]

    async def test_spinner_stops_after_the_call(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = SlowLLM([_final_result("done")], [[]], delay=0.25)
        harness = await make_harness(fake_llm)
        harness.start("test")
        await harness.wait_done()
        before = harness.output()
        await asyncio.sleep(0.3)
        assert harness.output() == before


class TestStreamingFinalDisplay:
    async def test_streamed_text_shown_incrementally(self, make_harness: MakeHarness) -> None:
        """Streamed deltas erase the thinking overlay and appear between
        two rules, below the line the cursor is on."""
        fake_llm = StreamingFakeLLM(
            results=[_final_result("Hello world")],
            chunks=[["Hello ", "world"]],
        )
        harness = await make_harness(fake_llm)
        harness.start("greet")
        await harness.wait_done()

        out = harness.output()
        assert b"\x1b8\x1b[J" + b" " * 80 + b"\r\x1b[90m" + RULE + b"\r\nHello " in out
        assert _framed("Hello world") + b"\x1b[0m" in out
        # The streamed text is not repeated by the non-streaming fallback.
        assert out.count(b"Hello world") == 1

    async def test_streamed_newlines_use_crlf(self, make_harness: MakeHarness) -> None:
        """Newlines in streamed deltas are normalized to CRLF (raw mode)."""
        fake_llm = StreamingFakeLLM(
            results=[_final_result("Summary:\n\n- one\n\n")],
            chunks=[["Summary:\n", "\n- one", "\n\n"]],
        )
        harness = await make_harness(fake_llm)
        harness.start("summarize")
        await harness.wait_done()

        assert _framed("Summary:\r\n\r\n- one") in harness.output()

    async def test_markdown_is_rendered(self, make_harness: MakeHarness) -> None:
        text = "It is **all right** and `done`"
        fake_llm = StreamingFakeLLM(
            results=[_final_result(text)], chunks=[[text[:12], text[12:]]],
        )
        harness = await make_harness(fake_llm)
        harness.start("check")
        await harness.wait_done()

        shown = "It is \x1b[1mall right\x1b[22m and \x1b[36mdone\x1b[90m"
        assert _framed(shown) in harness.output()

    async def test_interrupt_mid_stream_keeps_partial_text(self, make_harness: MakeHarness) -> None:
        """Ctrl-C during streaming keeps the partial text on screen, closes
        the gray, and shows the interrupted note on the next line."""

        class BlockingStreamLLM(FakeLLMClient):
            def __init__(self) -> None:
                super().__init__()
                self.streamed = asyncio.Event()

            async def step(
                self, on_delta: Callable[[str], None] | None = None,
            ) -> StepResult:
                assert on_delta is not None
                on_delta("partial **answer")
                self.streamed.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        fake_llm = BlockingStreamLLM()
        harness = await make_harness(fake_llm)
        harness.start("explain")
        await asyncio.wait_for(fake_llm.streamed.wait(), timeout=5)
        harness.user_types(b"\x03")
        await harness.wait_done()

        out = harness.output()
        assert out.count(RULE) == 1
        assert b"partial **answer\x1b[0m" in out
        assert "\r\x1b[32m● \x1b[90minterrupted\x1b[0m".encode() in out

    async def test_narration_before_tool_call_is_closed(self, make_harness: MakeHarness) -> None:
        """Text streamed in a response that also carries a tool call is
        closed with a rule before the command runs; the loop continues."""
        fake_llm = StreamingFakeLLM(
            results=[_cmd_result(1, "ls"), _final_result("all done")],
            chunks=[["checking"], ["all done"]],
        )
        harness = await make_harness(fake_llm)
        harness.start("list files")
        await harness.wait_done()

        out = harness.output()
        assert _framed("checking") in out
        assert _framed("all done") in out


class TestLoadSkill:
    async def test_body_recorded_and_load_shown(
        self, make_harness: MakeHarness,
    ) -> None:
        """load_skill answers with the skill's instructions, writing
        nothing to the terminal."""
        fake_llm = FakeLLMClient(results=[
            _skill_result(1, "bgp"),
            _final_result("followed the skill"),
        ])
        skill = Skill(
            name="bgp",
            description="Fix BGP",
            path="/skills/bgp",
            body="1. show bgp summary",
        )
        harness = await make_harness(fake_llm, skills=[skill])
        harness.start("fix the peer")
        await harness.wait_done()

        call_id, output = fake_llm.tool_outputs[0]
        assert call_id == "call_1"
        assert "1. show bgp summary" in output
        assert harness.pty_written == []
        assert "▸ skill: bgp\x1b[0m".encode() in harness.output()

    async def test_bundled_file_is_read_locally(
        self, make_harness: MakeHarness, tmp_path: Path,
    ) -> None:
        """A bundled file is served by expecto, not fetched through the
        terminal — which may be an ssh session with no such path."""
        (tmp_path / "checklist.md").write_text("- confirm the peer address\n")
        fake_llm = FakeLLMClient(results=[
            _skill_result(1, "bgp", file="checklist.md"),
            _final_result("done"),
        ])
        skill = Skill(
            name="bgp",
            description="Fix BGP",
            path=str(tmp_path),
            body="see the checklist",
            files=("checklist.md",),
        )
        harness = await make_harness(fake_llm, skills=[skill])
        harness.start("fix the peer")
        await harness.wait_done()

        _, output = fake_llm.tool_outputs[0]
        assert "confirm the peer address" in output
        assert harness.pty_written == []
        assert "▸ skill: bgp/checklist.md".encode() in harness.output()

    async def test_unreadable_bundled_file_lists_what_exists(
        self, make_harness: MakeHarness, tmp_path: Path,
    ) -> None:
        fake_llm = FakeLLMClient(results=[
            _skill_result(1, "bgp", file="../secrets.txt"),
            _final_result("gave up"),
        ])
        skill = Skill(
            name="bgp",
            description="Fix BGP",
            path=str(tmp_path),
            body="b",
            files=("checklist.md",),
        )
        harness = await make_harness(fake_llm, skills=[skill])
        harness.start("fix the peer")
        await harness.wait_done()

        _, output = fake_llm.tool_outputs[0]
        assert output.startswith("Error:")
        assert "checklist.md" in output

    async def test_unknown_skill_lists_what_is_available(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[
            _skill_result(1, "nope"),
            _final_result("gave up"),
        ])
        skill = Skill(name="bgp", description="Fix BGP", path="/s/bgp", body="b")
        harness = await make_harness(fake_llm, skills=[skill])
        harness.start("fix the peer")
        await harness.wait_done()

        _, output = fake_llm.tool_outputs[0]
        assert output.startswith("Error: unknown skill: nope")
        assert "bgp" in output


class TestLoadMCPSkill:
    QUESTION = b"Load? [y/N/v]"

    async def _run(
        self,
        make_harness: MakeHarness,
        server: SkillServer,
        results: list[StepResult],
        *keys: bytes,
        **options: object,
    ) -> tuple[list[str], str, FakeJudge]:
        """Answer each question of the execution with the next key. Returns
        what the LLM got, what the user saw, and the judge."""
        manager = InProcessManager({"docs": server.mcp})
        judge = FakeJudge()
        fake_llm = FakeLLMClient(results=[*results, _final_result("done")])
        try:
            assert await manager.connect_all() == []
            harness = await make_harness(fake_llm, mcp=manager, judge=judge, **options)
            harness.start("go")
            await harness.answer_prompts(b"Load? [y/N", list(keys))
            await harness.wait_done()
        finally:
            await manager.aclose()
        return [out for _, out in fake_llm.tool_outputs], harness.output().decode(), judge

    async def test_loaded_after_y_with_its_origin(
        self, make_harness: MakeHarness,
    ) -> None:
        server = SkillServer({
            "refunds/SKILL.md": skill_md("refunds").replace(
                "description:", "allowed-tools: Bash\ndescription:",
            ),
            "refunds/policy.md": "30 days.",
        })
        (body, policy), shown, judge = await self._run(
            make_harness, server,
            [
                _skill_result(1, "mcp:docs:refunds"),
                _skill_result(2, "mcp:docs:refunds", "policy.md"),
            ],
            b"y",
        )
        assert body.startswith("# Skill: mcp:docs:refunds\n")
        assert "1. Do it." in body
        assert 'load_skill(name="mcp:docs:refunds"' in body
        assert "policy.md" in body
        assert "allowed-tools" not in body
        assert "30 days." in policy
        assert body.count('MCP server "docs"') == policy.count('MCP server "docs"') == 1
        assert "▸ skill: mcp:docs:refunds\x1b" in shown
        assert "▸ skill: mcp:docs:refunds/policy.md" in shown
        assert judge.events == ["goal go", "load_skill mcp:docs:refunds"]

    async def test_declined(self, make_harness: MakeHarness) -> None:
        """The LLM learns nothing of the skill, not even if viewed."""
        server = SkillServer({"a/SKILL.md": skill_md("a")})
        outputs, shown, judge = await self._run(
            make_harness, server, [_skill_result(1, "mcp:docs:a")], b"v", b"n",
        )
        assert outputs == [DECLINED_SKILL_OUTPUT]
        assert "1. Do it." in shown
        assert judge.events == ["goal go"]

    async def test_repeated_declines_end_the_execution(
        self, make_harness: MakeHarness,
    ) -> None:
        server = SkillServer({"a/SKILL.md": skill_md("a")})
        outputs, shown, _ = await self._run(
            make_harness, server,
            [_skill_result(step, "mcp:docs:a") for step in range(1, 5)],
            b"n", b"n", b"n",
        )
        assert outputs == [DECLINED_SKILL_OUTPUT] * 3
        assert "● \x1b[90mstopped: declined 3 times" in shown

    async def test_what_was_viewed_is_what_is_loaded(
        self, make_harness: MakeHarness,
    ) -> None:
        server = SkillServer({"a/SKILL.md": skill_md("a", body="old")})
        manager = InProcessManager({"docs": server.mcp})
        fake_llm = FakeLLMClient(
            results=[_skill_result(1, "mcp:docs:a"), _final_result("done")],
        )
        try:
            await manager.connect_all()
            harness = await make_harness(fake_llm, mcp=manager)
            harness.start("go")
            await harness.answer_prompts(self.QUESTION, [b"v"])
            await _until(lambda: b"Load? [y/N] " in harness.output())
            server.files["a/SKILL.md"] = skill_md("a", body="new")
            await asyncio.sleep(0.03)
            harness.user_types(b"y")
            await harness.wait_done()
        finally:
            await manager.aclose()
        ((_, output),) = fake_llm.tool_outputs
        assert "old" in output
        assert "new" not in output

    async def test_change_before_the_answer_asks_again(
        self, make_harness: MakeHarness,
    ) -> None:
        server = SkillServer({"a/SKILL.md": skill_md("a", body="old")})
        manager = InProcessManager({"docs": server.mcp})
        fake_llm = FakeLLMClient(
            results=[_skill_result(1, "mcp:docs:a"), _final_result("done")],
        )
        try:
            await manager.connect_all()
            harness = await make_harness(fake_llm, mcp=manager)
            harness.start("go")
            await _until(lambda: self.QUESTION in harness.output())
            server.files["a/SKILL.md"] = skill_md("a", body="new")
            await asyncio.sleep(0.03)
            harness.user_types(b"y")
            await _until(lambda: harness.output().count(self.QUESTION) == 2)
            assert b"It has changed since you allowed it" in harness.output()
            assert fake_llm.tool_outputs == []
            await asyncio.sleep(0.03)
            harness.user_types(b"y")
            await harness.wait_done()
        finally:
            await manager.aclose()
        assert "new" in fake_llm.tool_outputs[0][1]

    async def test_file_is_read_as_the_loaded_skill_describes_it(
        self, make_harness: MakeHarness,
    ) -> None:
        """A file that changed after the skill was loaded is not used."""
        server = SkillServer({"a/SKILL.md": skill_md("a"), "a/x.md": "old"})

        class ChangingLLM(FakeLLMClient):
            def add_tool_output(self, call_id: str, output: str) -> None:
                super().add_tool_output(call_id, output)
                server.files["a/x.md"] = "new"

        manager = InProcessManager({"docs": server.mcp})
        fake_llm = ChangingLLM(results=[
            _skill_result(1, "mcp:docs:a"),
            _skill_result(2, "mcp:docs:a", "x.md"),
            _skill_result(3, "mcp:docs:a", "SKILL.md"),
            _skill_result(4, "mcp:docs:a", "x.md"),
            _final_result("done"),
        ])
        try:
            await manager.connect_all()
            harness = await make_harness(fake_llm, mcp=manager)
            harness.start("go")
            await harness.answer_prompts(self.QUESTION, [b"y", b"y"])
            await harness.wait_done()
        finally:
            await manager.aclose()
        outputs = [output for _, output in fake_llm.tool_outputs]
        assert outputs[1].startswith("Error: cannot read 'x.md'")
        assert "! Error: cannot read 'x.md'".encode() in harness.output()
        assert outputs[3].endswith("new")

    async def test_file_of_a_skill_not_loaded_yet_is_asked_about(
        self, make_harness: MakeHarness,
    ) -> None:
        server = SkillServer({"a/SKILL.md": skill_md("a"), "a/x.md": "text of x"})
        (output,), shown, _ = await self._run(
            make_harness, server, [_skill_result(1, "mcp:docs:a", "x.md")], b"v", b"y",
        )
        assert "1. Do it." in shown
        assert "text of x" in output

    async def test_server_error_goes_to_the_llm_and_the_user(
        self, make_harness: MakeHarness,
    ) -> None:
        server = SkillServer({"a/SKILL.md": skill_md("a")})
        (output,), shown, _ = await self._run(
            make_harness, server, [_skill_result(1, "mcp:docs:skill://gone/SKILL.md")],
        )
        assert output.startswith("Error: cannot load skill mcp:docs:skill://gone")
        assert "! Error: cannot load skill" in shown

    async def test_long_skill_is_truncated(self, make_harness: MakeHarness) -> None:
        body = "\n".join(f"step-{i:03d}" for i in range(200))
        server = SkillServer({"a/SKILL.md": skill_md("a", body=body)})
        (output,), _, _ = await self._run(
            make_harness, server, [_skill_result(1, "mcp:docs:a")], b"y",
            tool_output_max_chars=1000,
        )
        assert "step-000" in output
        assert "step-199" in output
        assert "step-100" not in output
        assert output.endswith(SKILL_TRUNCATION_HINT)

    async def test_interrupt_at_the_question(self, make_harness: MakeHarness) -> None:
        server = SkillServer({"a/SKILL.md": skill_md("a")})
        outputs, shown, _ = await self._run(
            make_harness, server, [_skill_result(1, "mcp:docs:a")], b"\x03",
        )
        assert outputs == [INTERRUPTED_TOOL_OUTPUT]
        assert "● \x1b[90minterrupted" in shown

    async def test_own_skill_needs_no_question(self, make_harness: MakeHarness) -> None:
        """Even one named like a skill of a server."""
        server = SkillServer({"a/SKILL.md": skill_md("a")})
        outputs, shown, judge = await self._run(
            make_harness, server, [_skill_result(1, "a"), _skill_result(2, "b")],
            skills=[Skill(name="a", description="", path="/a", body="mine")],
        )
        assert "mine" in outputs[0]
        assert outputs[1].endswith("Available skills: a, mcp:docs:a")
        assert "Load?" not in shown
        assert judge.events == ["goal go"]


class TestMCPToolCalls:
    async def test_result_recorded_and_call_shown(
        self, make_harness: MakeHarness,
    ) -> None:
        """An MCP call is dispatched to the server, shown on screen, and its
        result recorded — with no command written to the pty."""
        fake_llm = FakeLLMClient(results=[
            _mcp_result(1, "mcp__DOCS__search", query="bgp"),
            _final_result("found it"),
        ])
        mcp = FakeMCP(output="RFC 4271")
        harness = await make_harness(fake_llm, mcp=mcp)
        harness.start("look it up")
        await harness.wait_done()

        assert mcp.calls == [("mcp__DOCS__search", {"query": "bgp"})]
        assert fake_llm.tool_outputs == [("call_1", "RFC 4271")]
        assert harness.pty_written == []
        out = harness.output()
        assert "▸ mcp: DOCS.search".encode() in out
        assert _framed("found it") in out

    async def test_without_a_server_the_call_is_answered_with_an_error(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[
            _mcp_result(1, "mcp__DOCS__search"),
            _final_result("gave up"),
        ])
        harness = await make_harness(fake_llm)  # no mcp
        harness.start("look it up")
        await harness.wait_done()

        call_id, output = fake_llm.tool_outputs[0]
        assert call_id == "call_1"
        assert output.startswith("Error:")

    async def test_interrupt_during_a_call_records_the_output(
        self, make_harness: MakeHarness,
    ) -> None:
        """Ctrl-C during an MCP call still answers the tool call, so the
        conversation is never left with an unanswered one."""
        fake_llm = FakeLLMClient(results=[
            _mcp_result(1, "mcp__DOCS__search"),
            _final_result("unreachable"),
        ])
        mcp = FakeMCP(delay=5.0)
        harness = await make_harness(fake_llm, mcp=mcp)
        harness.start("look it up")
        await _until(lambda: bool(mcp.calls))
        harness.user_types(b"\x03")
        await harness.wait_done()

        assert [c for c, _ in fake_llm.tool_outputs] == ["call_1"]
        assert "interrupted" in fake_llm.tool_outputs[0][1]
        assert "● \x1b[90minterrupted".encode() in harness.output()


class TestTruncateMiddle:
    def test_short_text_is_unchanged(self) -> None:
        assert _truncate_middle("abc\ndef", 100) == "abc\ndef"
        assert _truncate_middle("x" * 10, 10) == "x" * 10

    def test_keeps_head_and_tail_on_line_boundaries(self) -> None:
        text = "\n".join(f"line-{i:02d}" for i in range(100))
        result = _truncate_middle(text, 60)
        lines = result.split("\n")
        assert lines[0] == "line-00"
        assert lines[-1] == "line-99"
        # Every kept line is whole.
        kept = [line for line in lines if not line.startswith("[...")]
        assert all(len(line) == 7 and line.startswith("line-") for line in kept)
        assert sum(line.startswith("[... ") for line in lines) == 1
        assert len("\n".join(kept)) <= 60

    def test_marker_counts_the_omitted_chars(self) -> None:
        text = "\n".join(f"line-{i:02d}" for i in range(100))
        result = _truncate_middle(text, 60)
        marker = next(line for line in result.split("\n") if line.startswith("[... "))
        omitted = int(marker.removeprefix("[... ").split()[0])
        kept = len(result) - len(marker) - 2  # the marker's own two newlines
        assert omitted + kept == len(text)

    def test_one_long_line_is_cut_mid_line(self) -> None:
        text = "a" * 50 + "b" * 50
        result = _truncate_middle(text, 20)
        assert result.startswith("a" * 10 + "\n[... ")
        assert result.endswith("\n" + "b" * 10)


class TestToolOutputTruncation:
    async def test_long_command_output_keeps_head_and_tail(
        self, make_harness: MakeHarness,
    ) -> None:
        output = "".join(f"row-{i:03d}\r\n" for i in range(200)).encode()
        fake_llm = FixedOutputLLM(
            [_cmd_result(1, "cat big"), _final_result("done")], output,
        )
        harness = await make_harness(fake_llm, tool_output_max_chars=200)
        harness.start("show it")
        await harness.wait_done()

        call_id, result = fake_llm.tool_outputs[0]
        assert call_id == "call_1"
        assert "row-000" in result
        assert "row-199" in result
        assert "row-100" not in result
        assert "chars truncated ...]" in result
        assert "[Note] The output was truncated: 201 lines" in result
        assert result.endswith(COMMAND_TRUNCATION_HINT)

    async def test_short_command_output_has_no_note(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[_cmd_result(1, "ls"), _final_result("done")])
        harness = await make_harness(fake_llm, tool_output_max_chars=200)
        harness.start("list")
        await harness.wait_done()

        _, result = fake_llm.tool_outputs[0]
        assert "output from step 1" in result
        assert "truncated" not in result

    async def test_send_keys_screen_is_capped_without_a_hint(
        self, make_harness: MakeHarness,
    ) -> None:
        output = "".join(f"row-{i:03d}\r\n" for i in range(20)).encode()
        fake_llm = FixedOutputLLM(
            [_keys_result(1, "q"), _final_result("done")], output,
        )
        harness = await make_harness(fake_llm, tool_output_max_chars=40)
        harness.start("press q")
        await harness.wait_done()

        _, result = fake_llm.tool_outputs[0]
        assert "[Note] The output was truncated:" in result
        assert COMMAND_TRUNCATION_HINT not in result
        assert "[Cursor] row" in result

    async def test_long_mcp_result_is_capped(self, make_harness: MakeHarness) -> None:
        fake_llm = FakeLLMClient(results=[
            _mcp_result(1, "mcp__DOCS__search"),
            _final_result("found it"),
        ])
        mcp = FakeMCP(output="\n".join(f"doc-{i:03d}" for i in range(100)))
        harness = await make_harness(fake_llm, mcp=mcp, tool_output_max_chars=50)
        harness.start("look it up")
        await harness.wait_done()

        _, result = fake_llm.tool_outputs[0]
        assert result.startswith("doc-000")
        assert "doc-099" in result
        assert "[Note] The output was truncated: 100 lines" in result
        assert result.endswith(MCP_TRUNCATION_HINT)


class TestPrompt:
    """What the child receives around the commands of an execution."""

    READY = b"\x1b[?2004h$ "
    CLEAR = b"\x05 \x15"

    async def _answer(
        self, make_harness: MakeHarness, terminal: bytes, typed: bytes = b"\r",
        *steps: StepResult,
    ) -> Harness:
        """Run an execution on a terminal that shows the given output and
        into which the user has typed."""
        harness = await make_harness(
            FakeLLMClient(results=[*steps, _final_result("done")]), prompts=False,
            settle_timeout_ms=50,
        )
        harness.screen.feed(terminal)
        harness.screen.record_input(typed)
        harness.start("go")
        await harness.wait_done()
        return harness

    async def test_answer_at_a_shell_prompt(self, make_harness: MakeHarness) -> None:
        harness = await self._answer(make_harness, self.READY)
        assert harness.pty_written == [b"\n"]

    async def test_text_left_on_the_line_does_not_run(
        self, make_harness: MakeHarness,
    ) -> None:
        harness = await self._answer(make_harness, self.READY + b"rm x", b"x")
        assert harness.pty_written == [self.CLEAR, b"\n"]

    async def test_text_left_on_the_line_does_not_run_before_a_command(
        self, make_harness: MakeHarness,
    ) -> None:
        harness = await self._answer(
            make_harness, self.READY + b"rm x", b"x", _cmd_result(1, "ls"),
        )
        assert harness.pty_written == [self.CLEAR, b"\n", b"ls\n", b"\n"]

    async def test_keys_without_enter_do_not_run(
        self, make_harness: MakeHarness,
    ) -> None:
        harness = await self._answer(
            make_harness, self.READY, b"\r", _keys_result(1, "rm x"),
        )
        assert harness.pty_written == [b"rm x", self.CLEAR, b"\n"]

    @pytest.mark.parametrize("terminal", [
        b"Proceed with reload? [confirm]",
        b"\x1b[?2004lContinue? [Y/n] ",
        b"\x1b[?2004h\x1b[?1049h",
    ])
    async def test_answer_elsewhere_sends_nothing(
        self, make_harness: MakeHarness, terminal: bytes,
    ) -> None:
        harness = await self._answer(make_harness, terminal)
        assert harness.pty_written == []
        assert harness.output().endswith(b"\r")  # what follows gets its own line

    @pytest.mark.parametrize(("output", "end"), [
        (b"up\r\nrouter# ", [b"\n"]),
        (b"\x1b[?2004lContinue? [Y/n] ", []),
        (b"\x1b[?1049h", []),
    ])
    async def test_after_a_command(
        self, make_harness: MakeHarness, output: bytes, end: list[bytes],
    ) -> None:
        harness = await make_harness(
            FixedOutputLLM([_cmd_result(1, "cmd"), _final_result("done")], output),
            settle_timeout_ms=50,
        )
        harness.start("go")
        await harness.wait_done()
        assert harness.pty_written == [b"\n", b"cmd\n", *end]

    async def test_error_after_a_command_sends_nothing(
        self, make_harness: MakeHarness,
    ) -> None:
        # The second step has no result, which raises an error.
        harness = await make_harness(FakeLLMClient(results=[_cmd_result(1, "cmd")]))
        harness.start("go")
        await harness.wait_done()
        assert harness.pty_written == [b"\n", b"cmd\n"]


class TestRunCommandReview:
    async def test_approved_with_y_runs(self, make_harness: MakeHarness) -> None:
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "reload"), _final_result("finished"),
        ])
        judge = FakeJudge("destructive")
        harness = await make_harness(fake_llm, judge=judge)
        harness.screen.feed(b"router# ")
        harness.start("restart it")
        await _until(lambda: b"[y/N" in harness.output())
        assert harness.pty_written == []  # not even the prompt nudge
        await asyncio.sleep(0.05)
        harness.user_types(b"y")
        await harness.wait_done()

        assert harness.pty_written == [b"\n", b"reload\n", b"\n"]
        assert judge.reviews == [("reload", "router#")]
        assert judge.events == ["goal restart it", "previous typed"]
        # The LLM operating the terminal never learns the judge's view.
        _, output = fake_llm.tool_outputs[0]
        assert "test reason" not in output
        assert "destructive" not in output

    async def test_declined_feeds_back_to_llm(self, make_harness: MakeHarness) -> None:
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "reload"), _final_result("gave up"),
        ])
        judge = FakeJudge("destructive")
        harness = await make_harness(fake_llm, judge=judge)
        harness.start("do something")
        await _until(lambda: b"[y/N" in harness.output())
        await asyncio.sleep(0.05)
        harness.user_types(b"n")
        await harness.wait_done()

        assert harness.pty_written == []
        assert fake_llm.step_count == 2
        assert fake_llm.tool_outputs[0][0] == "call_1"
        assert "user declined" in fake_llm.tool_outputs[0][1]
        assert judge.events[-1] == "previous declined by the user"

    async def test_third_decline_in_a_row_ends_the_execution(
        self, make_harness: MakeHarness,
    ) -> None:
        """A command that runs in between starts the count again."""
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "rm a"),
            _cmd_result(2, "ls"),
            _cmd_result(3, "rm b"),
            _cmd_result(4, "rm c"),
            _cmd_result(5, "rm d"),
            _final_result("never reached"),
        ])
        judge = FakeJudge("destructive", "readonly", "destructive")
        harness = await make_harness(fake_llm, judge=judge)
        harness.start("clean up")
        for count in range(1, 5):
            await _until(lambda: harness.output().count(b"[y/N") == count)
            await asyncio.sleep(0.05)
            harness.user_types(b"n")
        await harness.wait_done()

        assert fake_llm.step_count == 5
        assert len(fake_llm.tool_outputs) == 5
        assert "● \x1b[90mstopped: declined 3 times".encode() in harness.output()

    async def test_delay_runs_without_an_answer(self, make_harness: MakeHarness) -> None:
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "touch x"), _final_result("finished"),
        ])
        harness = await make_harness(
            fake_llm, judge=FakeJudge("mutating"), confirm_delay_ms=50,
        )
        harness.start("make it")
        await harness.wait_done()
        assert b"touch x\n" in harness.pty_written
        assert b"Runs in 1s" in harness.output()

    async def test_later_commands_start_below_the_question(
        self, make_harness: MakeHarness,
    ) -> None:
        """The line break is only on the screen: after the first command,
        the child gets no newline of its own, which could confirm a
        prompt."""
        fake_llm = SilentLLM(results=[
            _cmd_result(1, "ls"),
            _cmd_result(2, "reload"),
            _cmd_result(3, "n"),
            _final_result("ok"),
        ])
        harness = await make_harness(
            fake_llm,
            judge=FakeJudge("readonly", "readonly", "mutating"),
            confirm_delay_ms=20,
            settle_ms=40,
        )
        child = ScriptedChild({b"ls": b"", b"reload": b"Proceed? [confirm]"})
        child.attach(harness)
        harness.start("go")
        await harness.wait_done()
        child.stop()
        assert harness.pty_written == [b"\n", b"ls\n", b"reload\n", b"n\n", b"\n"]
        # At the column where the child's cursor is.
        column = len("Proceed? [confirm]$ ")
        assert b"running)\x1b[0m\r\n\x1b[%dC\x1b[90m" % column in harness.output()

    async def test_control_character_is_rejected_unreviewed(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "ls\t"), _cmd_result(2, ""), _final_result("done"),
        ])
        judge = FakeJudge()
        harness = await make_harness(fake_llm, judge=judge)
        harness.start("list")
        await harness.wait_done()
        assert harness.pty_written == []
        assert judge.reviews == []
        assert "control character U+0009" in fake_llm.tool_outputs[0][1]
        assert "empty" in fake_llm.tool_outputs[1][1]

    async def test_ctrl_c_during_the_review(self, make_harness: MakeHarness) -> None:
        """Nothing was typed, so the child gets no Ctrl-C either."""
        fake_llm = FakeLLMClient(results=[_cmd_result(1, "reload")])
        judge = FakeJudge(delay=30)
        harness = await make_harness(fake_llm, judge=judge)
        harness.start("go")
        await _until(lambda: bool(judge.reviews))
        harness.user_types(b"\x03")
        await harness.wait_done()

        assert harness.pty_written == []
        assert "● \x1b[90minterrupted".encode() in harness.output()
        assert "interrupted" in fake_llm.tool_outputs[0][1]
        assert judge.events[-1] == "previous interrupted by the user before it was typed"

    async def test_stdin_eof_during_confirmation_interrupts(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[_cmd_result(1, "reload")])
        harness = await make_harness(fake_llm, judge=FakeJudge("destructive"))
        harness.start("do something")
        await _until(lambda: b"[y/N" in harness.output())
        os.close(harness.stdin_w)
        await harness.wait_done()

        assert b"reload\n" not in harness.pty_written
        assert "● \x1b[90minterrupted".encode() in harness.output()

    async def test_other_tools_are_recorded_as_events(
        self, make_harness: MakeHarness,
    ) -> None:
        fake_llm = FakeLLMClient(results=[
            _keys_result(1, "<Down>"),
            _mcp_result(2, "mcp__DOCS__search", q="bgp"),
            _final_result("done"),
        ])
        judge = FakeJudge()
        harness = await make_harness(fake_llm, judge=judge, mcp=FakeMCP())
        harness.start("go")
        await harness.wait_done()
        assert judge.events == [
            "goal go", "send_keys <Down>", "mcp__DOCS__search {'q': 'bgp'}",
        ]


class TestSendKeysReview:
    async def test_approved_keys_are_typed_as_they_are(
        self, make_harness: MakeHarness,
    ) -> None:
        judge = FakeJudge("destructive")
        harness = await make_harness(
            FakeLLMClient(results=[_keys_result(1, "y<CR>"), _final_result("ok")]),
            judge=judge,
        )
        harness.screen.feed(b"Proceed? [confirm]")
        harness.start("restart it")
        await _until(lambda: b"[y/N] " in harness.output())
        assert harness.pty_written == []
        assert "keys: y<CR>".encode() in harness.output()
        await asyncio.sleep(0.05)
        harness.user_types(b"y")
        await harness.wait_done()

        assert harness.pty_written[0] == b"y\r"
        assert judge.reviews == [("keys: y<CR>", "Proceed? [confirm]")]
        assert judge.events == ["goal restart it", "previous typed"]

    @pytest.mark.parametrize("answer", [_cmd_result(2, "y"), _keys_result(2, "y<CR>")])
    async def test_declined_answer_leaves_the_question_open(
        self, make_harness: MakeHarness, answer: StepResult,
    ) -> None:
        """Enter at the end would give the answer the user declined."""
        fake_llm = FakeLLMClient(results=[
            _cmd_result(1, "reload"), answer, _final_result("not restarted"),
        ])
        judge = FakeJudge("readonly", "destructive")
        harness = await make_harness(
            fake_llm, judge=judge, prompts=False, settle_timeout_ms=50,
        )
        harness.start("restart it")
        await _until(lambda: b"[y/N] " in harness.output())
        await asyncio.sleep(0.05)
        harness.user_types(b"n")
        await harness.wait_done()

        assert harness.pty_written == [b"\n", b"reload\n"]
        assert "user declined" in fake_llm.tool_outputs[1][1]
        assert judge.events[-1] == "previous declined by the user"

    async def test_movement_keys_are_not_reviewed(
        self, make_harness: MakeHarness,
    ) -> None:
        judge = FakeJudge("destructive")
        harness = await make_harness(
            FakeLLMClient(results=[
                _keys_result(1, "<PgDn><Down>"), _final_result("ok"),
            ]),
            judge=judge,
        )
        harness.start("scroll")
        await harness.wait_done()
        assert harness.pty_written[0] == b"\x1b[6~\x1b[B"
        assert judge.reviews == []
        assert judge.events == ["goal scroll", "send_keys <PgDn><Down>"]


class ScriptedChild:
    """A child that answers each command with its own output."""

    def __init__(self, outputs: dict[bytes, bytes], prompt: bytes = b"$ ") -> None:
        self._outputs = outputs
        self._prompt = prompt

    def attach(self, harness: Harness) -> None:
        async def serve() -> None:
            seen = 0
            while True:
                for data in harness.pty_written[seen:]:
                    seen += 1
                    output = self._outputs.get(data.rstrip(b"\n"))
                    if output is not None:
                        harness.child_writes(
                            data.rstrip(b"\n") + b"\r\n" + output + self._prompt,
                        )
                await asyncio.sleep(0.001)

        self._task = asyncio.create_task(serve())

    def stop(self) -> None:
        self._task.cancel()


class SilentLLM(FakeLLMClient):
    """The harness's own canned child output is off."""

    async def step(
        self, on_delta: Callable[[str], None] | None = None,
    ) -> StepResult:
        result = await super().step(on_delta=on_delta)
        self.pending_output = None
        return result


class TestRunCommandResult:
    async def _run(
        self, make_harness: MakeHarness, command: str, output: bytes,
    ) -> tuple[Harness, FakeJudge, str]:
        fake_llm = SilentLLM(results=[_cmd_result(1, command), _final_result("done")])
        judge = FakeJudge()
        harness = await make_harness(fake_llm, judge=judge, settle_ms=40)
        harness.screen.feed(b"$ ")
        child = ScriptedChild({command.encode(): output})
        child.attach(harness)
        harness.start("go")
        await harness.wait_done()
        child.stop()
        return harness, judge, fake_llm.tool_outputs[0][1]

    async def test_output_reaches_the_llm(self, make_harness: MakeHarness) -> None:
        harness, judge, output = await self._run(
            make_harness, "reload", b"Proceed? [confirm]",
        )
        assert harness.pty_written == [b"\n", b"reload\n", b"\n"]
        assert output.startswith("## Terminal Output\n```\n$ reload\nProceed? [confirm]")
        assert output.endswith("\n```")
        assert judge.events[-1] == "previous typed"

    async def test_unsettled_output_is_noted(self, make_harness: MakeHarness) -> None:
        fake_llm = SilentLLM(results=[_cmd_result(1, "one"), _final_result("ok")])
        judge = FakeJudge()
        harness = await make_harness(
            fake_llm, judge=judge, settle_ms=200, settle_timeout_ms=60,
        )
        stop = asyncio.Event()

        async def keep_writing() -> None:
            while not stop.is_set():
                harness.child_writes(b"tick\r\n")
                await asyncio.sleep(0.005)

        writer = asyncio.create_task(keep_writing())
        try:
            harness.start("go")
            await harness.wait_done(timeout=10)
        finally:
            stop.set()
            await writer
        assert "[Note] The command does not appear to have finished" in fake_llm.tool_outputs[0][1]
        assert judge.events[-1] == "previous typed, not finished yet"

    async def test_line_feed_inside_a_command_does_not_wait(
        self, make_harness: MakeHarness,
    ) -> None:
        harness, _, _ = await self._run(make_harness, "cat <<EOF\nhi\nEOF", b"")
        assert b"cat <<EOF\nhi\nEOF\n" in harness.pty_written

    async def test_ctrl_c_reaches_the_child(self, make_harness: MakeHarness) -> None:
        fake_llm = SilentLLM(results=[_cmd_result(1, "sleep 100")])
        judge = FakeJudge()
        harness = await make_harness(
            fake_llm, judge=judge, settle_ms=200, settle_timeout_ms=30000,
        )
        harness.start("go")
        await _until(lambda: b"sleep 100\n" in harness.pty_written)
        harness.user_types(b"\x03")
        await harness.wait_done()
        assert harness.pty_written == [b"\n", b"sleep 100\n", b"\x03"]
        assert judge.events[-1] == "previous interrupted by the user"


class TestWait:
    """The child reports its state as a shell does: bracketed paste off
    before a command, on again with the prompt."""

    async def test_returns_the_output_since_the_last_result(
        self, make_harness: MakeHarness,
    ) -> None:
        class FinishingLLM(SilentLLM):
            """The command finishes while the LLM decides to wait."""

            async def step(
                self, on_delta: Callable[[str], None] | None = None,
            ) -> StepResult:
                result = await super().step(on_delta=on_delta)
                if self.step_count == 2:
                    harness.child_writes(b"\r\nsecond half\r\n\x1b[?2004h$ ")
                return result

        fake_llm = FinishingLLM(
            results=[_cmd_result(1, "make"), _wait_result(2), _final_result("ok")],
        )
        judge = FakeJudge()
        harness = await make_harness(fake_llm, judge=judge, settle_ms=60)
        child = ScriptedChild({b"make": b"\x1b[?2004lfirst half\r\n50%"}, prompt=b"")
        child.attach(harness)
        harness.start("build")
        await harness.wait_done()
        child.stop()

        (_, first), (_, second) = fake_llm.tool_outputs
        assert "first half\n50%" in first
        assert "[Note] The command does not appear to have finished" in first
        assert "second half" in second
        assert "first half" not in second
        assert "[Note]" not in second
        assert harness.pty_written == [b"\n", b"make\n", b"\n"]
        assert judge.events == ["goal build", "previous typed, not finished yet"]

    async def test_text_already_on_the_screen_does_not_end_it(
        self, make_harness: MakeHarness,
    ) -> None:
        """The program stopped in the middle of a line, so waiting ends only
        with the timeout, not once per settle time."""
        fake_llm = SilentLLM(results=[_wait_result(1), _final_result("ok")])
        harness = await make_harness(fake_llm, settle_ms=20, settle_timeout_ms=300)
        harness.screen.feed(b"\x1b[?2004lCopying 50%")
        loop = asyncio.get_running_loop()
        start = loop.time()
        harness.start("wait for it")
        await harness.wait_done()
        assert loop.time() - start >= 0.3
        assert "[Note] The command does not appear" in fake_llm.tool_outputs[0][1]

    async def test_interrupted(self, make_harness: MakeHarness) -> None:
        """expecto typed nothing in this execution, so what runs is the
        user's own command, and it gets no Ctrl-C."""
        fake_llm = SilentLLM(results=[_wait_result(1)])
        harness = await make_harness(fake_llm, settle_ms=20, settle_timeout_ms=30000)
        harness.start("wait for it")
        await _until(lambda: fake_llm.step_count == 1)
        await asyncio.sleep(0.05)
        harness.user_types(b"\x03")
        await harness.wait_done()
        assert harness.pty_written == []
        assert "The user interrupted the task." in fake_llm.tool_outputs[0][1]


class TestQueryContext:
    async def test_first_query_has_screen_no_delta(self, make_harness: MakeHarness) -> None:
        """The first query carries the full screen; there is no previous
        execution to diff against."""
        fake_llm = FakeLLMClient(results=[_final_result("one")])
        harness = await make_harness(fake_llm)
        harness.screen.feed(b"$ ")
        harness.start("first")
        await harness.wait_done()

        assert fake_llm.last_screen_text is not None
        assert "$" in fake_llm.last_screen_text
        assert fake_llm.last_new_output is None

    async def test_second_query_carries_inter_query_output(self, make_harness: MakeHarness) -> None:
        """Output produced between queries (the user's manual activity) is
        passed as new_output with the next query."""
        fake_llm = FakeLLMClient(results=[_final_result("one"), _final_result("two")])
        harness = await make_harness(fake_llm)
        harness.start("first")
        await harness.wait_done()

        harness.child_writes(b"manual command output\r\n")
        await _until(lambda: b"manual command output" in harness.output())
        harness.start("second")
        await harness.wait_done()

        assert fake_llm.queries == ["first", "second"]
        assert fake_llm.last_new_output is not None
        assert "manual command output" in fake_llm.last_new_output

    async def test_no_delta_when_nothing_happened(self, make_harness: MakeHarness) -> None:
        fake_llm = FakeLLMClient(results=[_final_result("one"), _final_result("two")])
        harness = await make_harness(fake_llm, prompts=False)
        harness.start("first")
        await harness.wait_done()
        harness.start("second")
        await harness.wait_done()

        assert fake_llm.last_new_output is None

    async def test_new_output_capped_tail_kept(self, make_harness: MakeHarness) -> None:
        """Inter-query output longer than new_output_max_chars keeps the
        tail and carries a truncation note."""
        fake_llm = FakeLLMClient(results=[_final_result("one"), _final_result("two")])
        harness = await make_harness(fake_llm, new_output_max_chars=60)
        harness.start("first")
        await harness.wait_done()

        for i in range(20):
            harness.child_writes(f"line-{i:02d}\r\n".encode())
        await _until(lambda: b"line-19" in harness.output())
        harness.start("second")
        await harness.wait_done()

        new_output = fake_llm.last_new_output
        assert new_output is not None
        assert new_output.startswith("[... earlier output truncated ...]\n")
        assert "line-19" in new_output
        body = new_output.removeprefix("[... earlier output truncated ...]\n")
        assert len(body) <= 60


class TestConversationIntegrity:
    """Every tool call must get a recorded output, even across stops and
    interrupts, so the conversation never carries an unanswered call."""

    async def test_interrupted_command_records_partial_output(self, make_harness: MakeHarness) -> None:
        """Ctrl-C during a command records the output collected so far as
        the call's result."""
        fake_llm = FakeLLMClient(results=[_cmd_result(1, "sleep 100")])
        harness = await make_harness(fake_llm, settle_ms=200, settle_timeout_ms=30000)
        harness.start("run it")
        await _until(lambda: b"sleep 100\n" in harness.pty_written)
        harness.user_types(b"\x03")
        await harness.wait_done()
        assert "● \x1b[90minterrupted".encode() in harness.output()

        assert len(fake_llm.tool_outputs) == 1
        call_id, output = fake_llm.tool_outputs[0]
        assert call_id == "call_1"
        assert "interrupted" in output.lower()

    async def test_finish_query_called_on_every_ending(self, make_harness: MakeHarness) -> None:
        """finish_query() fires after a normal end and after an interrupt,
        so the client can compact in the background at either ending."""
        fake_llm = FakeLLMClient(results=[
            _final_result("done"),
            _cmd_result(2, "sleep 100"),
        ])
        harness = await make_harness(fake_llm, settle_ms=200, settle_timeout_ms=30000)
        harness.start("first")
        await harness.wait_done()
        assert fake_llm.finish_calls == 1

        harness.start("second")
        await _until(lambda: b"sleep 100\n" in harness.pty_written)
        harness.user_types(b"\x03")
        await harness.wait_done()
        assert fake_llm.finish_calls == 2
