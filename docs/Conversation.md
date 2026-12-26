# Conversation history and compaction

## 1. Overview

expecto keeps one Chat Completions conversation for the entire session and holds its history itself. The LLM that reviews commands has a separate history (`Execution.md`).

```
system     system prompt
user       query 1: screen with scrollback + goal
assistant  tool call
tool       result
...
assistant  final answer
user       query 2: new output since the last execution + goal
...
```

## 2. Prompt cache

The prompt cache works only on an exact prefix, so every request extends the previous one. expecto only appends messages, replays responses exactly as received, and keeps the system prompt and tool definitions fixed for the session. Only two things break the prefix: compaction and changing the model, because each model has its own cache. Reasoning tokens are not carried over, a limitation of Chat Completions.

## 3. Query context

The first query of a conversation carries the screen with its scrollback. Later queries carry only the output produced since the last execution ended, because earlier screens are already in the history. That output tells the LLM what the user did by hand.

expecto trims both to `new_output_max_chars`, keeping the end because the latest output matters most. Trimmed output never reaches the LLM.

The goal comes last in the message, where the LLM weighs it most.

## 4. Tool results

The API requires a result for every tool call. expecto records one on every path so the next query can continue, including:

- refusal
- invalid arguments
- interruption, with the output so far and a note
- calls that never started

## 5. Compaction

Every request sends and bills the entire history, so it cannot grow without bound. When a query ends for any reason and the last prompt reaches `compact_thresh_percent` of `context_window`, expecto has the LLM summarize the session (environment, activities, notes) and resets the history to the system prompt.

The threshold is a percentage so it follows the window. The default of 75 leaves room for one query's tool results and the compaction request. If the backend reports no token usage, expecto estimates the size at 4 characters per token.

Compaction runs in the background after control returns to the user. The next query waits for it. Ctrl-C interrupts that wait, not the compaction.

The compaction request keeps the history and tool definitions with tool use disabled so it still hits the cache. expecto puts the summary in the next user message together with the screen, not in the system prompt, which must stay fixed.

If compaction fails, expecto keeps the history and retries after the next query. The error appears only in the JSONL log.
