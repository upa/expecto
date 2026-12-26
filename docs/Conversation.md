# Conversation history

## 1. Overview

expecto keeps one Chat Completions conversation for the entire session and holds its history itself. Only compaction (§5) and `/clear` (§6) start it over. The LLM that reviews commands has a separate history (`Execution.md`).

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

The prompt cache works only on an exact prefix, so every request extends the previous one. expecto only appends messages, replays responses exactly as received, and keeps the system prompt and tool definitions fixed for the session. Only compaction, clearing the conversation, and changing the model break the prefix; each model has its own cache. Reasoning tokens are not carried over, a limitation of Chat Completions.

## 3. Query context

The first query of a conversation carries the screen with its scrollback. Later queries carry only the output produced since the last execution ended, because earlier screens are already in the history. That output tells the LLM what the user did by hand.

expecto trims both to `new_output_max_chars`, keeping the end because the latest output matters most. Trimmed output never reaches the LLM.

The goal comes last in the message, where the LLM weighs it most.

## 4. Tool results

The API rejects a history in which a tool call has no result. expecto therefore records one for every call, even if the arguments were invalid, the user declined it, or it never started. After an interruption, the result is the output so far and a note.

## 5. Compaction

Every request sends and bills the entire history, so it cannot grow without bound. When a query ends for any reason and the last prompt reaches `compact_thresh_percent` of `context_window`, expecto has the LLM summarize the session (environment, activities, notes) and resets the history to the system prompt.

The threshold is a percentage so it follows the window. The default of 75 leaves room for one query's tool results and the compaction request. If the backend reports no token usage, expecto estimates the size at 4 characters per token.

Compaction runs in the background after control returns to the user. The next query waits for it. Ctrl-C interrupts that wait, not the compaction.

The compaction request keeps the history and the tool definitions, with tool use disabled, so that it can hit the cache. It also carries an answer schema, so a backend that places the schema before the messages may miss the cache. expecto puts the summary in the next user message, together with the screen and its scrollback, not in the system prompt, which must stay fixed.

If compaction fails, expecto keeps the history and retries after the next query. The error appears only in the JSONL log.

`/compact` starts compaction regardless of the size of the conversation. The user waits for it, so Ctrl-C cancels it, and a failure is shown on the terminal.

## 6. Clearing the conversation

`/clear` discards the history of the agent and of the judge without a summary. The judge also forgets the past goals, because the agent is no longer pursuing them. The token counts, the model, the effort, and the approvals for the session stay.

The terminal is not part of the conversation. The next query carries the screen with its scrollback, like the first query of a session, so the LLM still sees earlier output that is there.
