# The execution loop

## 1. Loop

The LLM calls a tool, expecto runs it and returns the result, and the loop repeats until a response contains no tool call. That response is the final answer. It is plain text so expecto can stream it, and has no success or failure field because expecto would do nothing different with it.

The loop has no step limit: long tasks are normal, a step count is a poor sign of a runaway, and the user watches with Ctrl-C at hand.

expecto uses the Chat Completions API because compatible backends support the Responses API poorly. It requests one tool call per response so the LLM reviews each result before acting. expecto returns LLM mistakes, such as invalid arguments or an unknown tool or key, as error results and never aborts the loop.

## 2. Terminal tools

- `run_command` types a command and Enter, then returns the new output.
- `send_keys` types raw keys for interactive prompts, full-screen programs, and interrupts, then returns the visible screen and cursor position because position matters more than new output in such programs.

See `Skills.md` for `load_skill` and `MCP.md` for MCP tools.

`send_keys` takes special keys as `<CR>`, `<Esc>`, or `<C-c>`, and a literal `<` as `<lt>`. expecto types a line break in the text as Enter because a bare LF is Ctrl-J, which programs bind differently: emacs indents, nano justifies. It types backslash escapes literally so `printf 'a\n'` arrives intact.

expecto has no separate tool for literal text. An unescaped `<` almost always produces an error the LLM can correct, which costs less than having it choose between two overlapping tools on every call.

`llm_input_char_interval` makes typing visible key by key. expecto always writes a named key whole, because a program would read a lone ESC as the Esc key. Typing time does not count toward `threshold_ms`.

## 3. Prompt nudge

The query text occupies the shell's prompt line, so a command typed right away would appear without a prompt. expecto sends a newline before the first `run_command` of an execution to get a fresh prompt.

expecto does not send this newline when the user submits the query: the terminal may show a full-screen program that a newline could damage, and the LLM must first see the terminal as it is. Once the LLM calls `send_keys`, expecto does not send the newline at all because the LLM is then driving the program on the terminal.

This newline submits any input the user left on the line, which may fail. Clearing the line with Ctrl-U first is worse, because bash and fish then repaint over part of the query text.

expecto ends every execution with one more newline to leave the user at a fresh prompt. This newline is unconditional, so a full-screen program that is still open receives it.

## 4. Settle detection

expecto treats output as settled when none arrives for `settle_ms`. It does not use prompt markers because they do not work over ssh or on vendor CLIs.

Output that continues past `threshold_ms` is not an error, because builds and downloads routinely take longer. expecto returns the output so far with a note, and the LLM decides whether to wait, interrupt, or do something else.

## 5. Result size

Without a cap, one `cat` of a large file could overflow the context window in the middle of a query, before compaction can run. expecto therefore cuts results of `run_command`, `send_keys`, and MCP tools to `tool_output_max_percent` of `model_context_window`, estimating 4 characters per token. The default of 4% is close to what Codex CLI and Claude Code allow.

The cut keeps the beginning and the end, where the first errors and final state are, and adds a note for the LLM.

## 6. Confirmation gate

The gate applies only to `run_command` and has three layers:

1. The LLM classifies each command as `read_only`, `mutating`, or `destructive`. It carries the main judgment because no static list covers the commands of every shell and device.
2. Built-in regex patterns and patterns from `dangerous_patterns.txt` raise a matching command to `destructive` and never lower a risk. The built-in patterns cover only unmistakably catastrophic commands.
3. Commands at or above `confirm_level` need the user's y/n.

expecto returns a refusal to the LLM as the result so it can take another approach. If a backend ignores the schema and omits the risk, expecto counts the command as `read_only`, and the patterns still apply.

The gate is not a guarantee: the classification is open to prompt injection and to the LLM's bias about its own actions.

`send_keys` bypasses the gate because expecto cannot classify key sequences (`:!rm -rf /` is just keys). MCP tools bypass it because the user chooses to configure the server. Both remain visible on the screen.

## 7. Interrupts

Ctrl-C cancels the execution at any point, restores the display, and shows `[expecto: interrupted]`. Keys already typed stay on the terminal, and a command already started may keep running.

At a y/n prompt, Ctrl-C and Esc mean "no" to that one command, and the execution continues. expecto discards all other keys pressed during an execution.

Any other failure, such as an API error, ends the execution with `[expecto: error: ...]`.

## 8. System prompt

The system prompt consists of four parts in order, fixed at startup (`Conversation.md`): the base prompt, the skill catalog, a note on MCP tools, and the user's `AGENTS.md`.

expecto introduces `AGENTS.md` as an addition that does not override the tool protocol or risk classification, so a user file cannot talk the LLM out of classifying honestly.
