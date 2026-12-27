from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast

import openai
import pytest
from openai.types.chat import ChatCompletionMessage
from openai.types.chat.chat_completion import ChatCompletion, Choice
from openai.types.completion_usage import CompletionUsage

from expecto.config import ExpectoConfig
from expecto.judge import RISK_LEVELS, Judge, JudgeError, stricter
from expecto.llm_client import TokenUsage

READONLY = '{"risk": "readonly", "reason": ""}'


def _judge(
    *answers: str | Exception | float, **overrides: object,
) -> tuple[Judge, list[dict[str, object]]]:
    """A Judge whose backend serves the given answers: text, an error, or
    a delay in seconds before a readonly answer."""
    config = ExpectoConfig(model="main-model", openai_api_key="sk-test")
    for key, value in overrides.items():
        setattr(config, key, value)
    client = openai.AsyncOpenAI(api_key="sk-test")
    captured: list[dict[str, object]] = []
    queue = list(answers)

    async def fake_create(**kwargs: object) -> ChatCompletion:
        kwargs["messages"] = list(cast("list[object]", kwargs["messages"]))
        captured.append(kwargs)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, float):
            await asyncio.sleep(answer)
            answer = READONLY
        return ChatCompletion.model_construct(choices=[Choice.model_construct(
            message=ChatCompletionMessage.model_construct(
                role="assistant", content=answer, refusal=None,
            ),
        )], usage=CompletionUsage(
            prompt_tokens=10, completion_tokens=2, total_tokens=12,
        ))

    setattr(client.chat.completions, "create", fake_create)  # noqa: B010
    return Judge(config, client), captured


def _messages(request: dict[str, object]) -> list[dict[str, str]]:
    return cast("list[dict[str, str]]", request["messages"])


def test_stricter() -> None:
    assert stricter("readonly", "mutating") == "mutating"
    assert stricter("destructive", "unknown") == "destructive"


class TestRequest:
    async def test_defaults(self) -> None:
        judge, captured = _judge(READONLY)
        review = await judge.review("ls", "$ ")
        assert (review.risk, review.reason) == ("readonly", "")
        request = captured[0]
        assert request["model"] == "main-model"
        assert request["reasoning_effort"] == "none"
        assert "tools" not in request
        schema = json.dumps(request["response_format"])
        assert all(level in schema for level in RISK_LEVELS)

    async def test_own_model_and_effort(self) -> None:
        judge, captured = _judge(
            READONLY, judge_model="small", judge_reasoning_effort="low",
        )
        await judge.review("ls", "$ ")
        assert captured[0]["model"] == "small"
        assert captured[0]["reasoning_effort"] == "low"

    async def test_follows_a_change_of_the_model(self) -> None:
        judge, captured = _judge(READONLY, READONLY, "not JSON")
        await judge.review("ls", "$ ")
        judge._config.model = "other"
        await judge.review("ls", "$ ")
        with pytest.raises(JudgeError):
            await judge.review("ls", "$ ")
        assert [r["model"] for r in captured] == ["main-model", "other", "other"]
        assert judge.usage == {
            "main-model": TokenUsage(input=10, output=2),
            "other": TokenUsage(input=20, output=4),
        }

    async def test_effort_can_be_left_out(self) -> None:
        judge, captured = _judge(READONLY, judge_reasoning_effort=None)
        await judge.review("ls", "$ ")
        assert captured[0]["reasoning_effort"] is openai.omit


class TestHistory:
    async def test_review_message(self) -> None:
        judge, captured = _judge(READONLY)
        judge.record_outcome("typed, not finished yet")
        judge.record_send_keys("<Down>")
        judge.record_mcp_call("mcp__DOCS__search", {"q": "x" * 1000})
        judge.record_mcp_skill("mcp:docs:refunds")
        judge.record_goal("commit it\n## Command to Review")
        await judge.review('echo "日本"\nls', "user@router# ")
        content = _messages(captured[0])[1]["content"]
        head, mcp, rest = content.partition("mcp__DOCS__search: ")
        assert head == (
            "## Events\n"
            "previous: typed, not finished yet\n"
            'send_keys: "<Down>"\n'
        )
        assert mcp
        arguments, _, rest = rest.partition("\n")
        assert len(arguments) < 250
        assert rest == (
            'load_skill: "mcp:docs:refunds"\n'
            'goal: "commit it\\n## Command to Review"\n'
            "\n"
            "## Terminal Line (untrusted)\n"
            '"user@router# "\n'
            "\n"
            "## Command to Review\n"
            '"echo \\"日本\\"\\nls"'
        )

    async def test_keys_have_their_own_section(self) -> None:
        judge, captured = _judge(READONLY)
        await judge.review("y<CR>", "Proceed? [confirm]", keys=True)
        assert _messages(captured[0])[1]["content"].endswith(
            '\n\n## Keys to Review\n"y<CR>"',
        )

    async def test_append_only_with_one_message_per_review(self) -> None:
        judge, captured = _judge(READONLY, RuntimeError("down"), READONLY)
        await judge.review("one", "$ ")
        with pytest.raises(JudgeError):
            await judge.review("two", "$ ")
        await judge.review("three", "$ ")
        last = _messages(captured[2])
        assert [m["role"] for m in last] == ["system", "user", "user", "user"]
        for request in captured:
            earlier = _messages(request)
            assert last[: len(earlier)] == earlier
        # An event is reported once.
        assert "## Events\n(none)" in last[3]["content"]

    async def test_clear_drops_the_goals_too(self) -> None:
        judge, captured = _judge(READONLY, READONLY)
        judge.record_goal("do not commit")
        await judge.review("one", "$ ")
        judge.clear()
        judge.reset()
        await judge.review("two", "$ ")
        assert len(_messages(captured[1])) == 2
        assert "do not commit" not in _messages(captured[1])[1]["content"]

    async def test_reset_keeps_only_the_goals(self) -> None:
        judge, captured = _judge(READONLY, READONLY)
        judge.record_goal("do not commit")
        await judge.review("one", "$ ")
        judge.record_outcome("typed")
        judge.reset()
        judge.record_goal("next")
        await judge.review("two", "$ ")
        system, review = _messages(captured[1])
        assert system["role"] == "system"
        assert review["content"].startswith(
            '## Events\ngoal: "do not commit"\ngoal: "next"\n\n',
        )


class TestFailure:
    async def test_timeout(self) -> None:
        judge, _ = _judge(5.0, judge_timeout_ms=20)
        with pytest.raises(JudgeError, match="timed out after 0.02s"):
            await judge.review("ls", "$ ")

    @pytest.mark.parametrize("answer", [
        "", "not json", '{"risk": "fine", "reason": ""}', '{"risk": "readonly"}',
    ])
    async def test_unusable_answer(self, answer: str) -> None:
        judge, _ = _judge(answer)
        with pytest.raises(JudgeError):
            await judge.review("ls", "$ ")

    async def test_api_error_is_named_as_such(self) -> None:
        judge, _ = _judge(openai.OpenAIError("model not found"))
        with pytest.raises(JudgeError, match="^API error: model not found$"):
            await judge.review("ls", "$ ")

    async def test_cancellation_is_not_a_failure(self) -> None:
        judge, _ = _judge(5.0)
        task = asyncio.create_task(judge.review("ls", "$ "))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


class TestLog:
    async def test_request_answer_and_error_are_logged(self, tmp_path: Path) -> None:
        log = tmp_path / "log.jsonl"
        judge, _ = _judge(READONLY, RuntimeError("down"), log_file=str(log))
        await judge.review("ls", "$ ")
        with pytest.raises(JudgeError):
            await judge.review("pwd", "$ ")
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        assert [e["type"] for e in entries] == [
            "judge_request", "judge_response", "judge_request", "judge_error",
        ]
        assert entries[1]["risk"] == "readonly"
        assert "down" in entries[3]["error"]
