# Terminal input and display

## 1. Hotkey under encoded keyboards

Programs such as vim and fish 4.x enable modifyOtherKeys or the kitty keyboard protocol. The terminal then sends Ctrl-/ as an escape sequence instead of the byte 0x1F, so a plain byte comparison misses the hotkey. expecto rewrites the encoded form of the keys it claims to the legacy byte and forwards everything else unchanged.

| claimed keys | states |
|:--|:--|
| the hotkey | all, because the child never receives it |
| Ctrl-C and Esc | query and executing |
| the Ctrl keys that edit the query | query |

In passthrough, rewriting the other keys would hand the child the legacy byte that it asked the terminal not to send.

An encoded sequence names the key pressed with Ctrl, and several keys yield the same control byte. expecto accepts all of them: Ctrl-/, Ctrl-_, and Ctrl-7 for 0x1F. The user may also hold Shift, because the keyboard layout decides whether `/` or `_` needs it, but not Alt or Super.

expecto does not recognize a sequence split across two reads. Waiting for the rest would delay a bare Esc that the program on the terminal needs immediately.

## 2. Terminal responses

A child may query the terminal, for example for the cursor position, and stop processing input until the reply arrives; fish 4.x does this at every prompt. The reply arrives as input, which expecto withholds in query and executing. expecto therefore picks the replies out of the input and forwards them; otherwise, an injected command would never run.

Only sequences that keyboards do not send count as replies: CSI reports such as cursor position and device attributes, and all OSC and DCS strings. F3 is an accepted exception and can reach the child, because some terminals encode it exactly like a cursor position report.

expecto treats a lone ESC at the end of a read as the Esc key. It holds a longer incomplete sequence because replies can split across reads, and forwards it to the child if it remains incomplete when execution ends.

## 3. Query line

The query is edited on one line with Left/Right, Home/End, Backspace, Delete, and Ctrl-A/E/B/F; Enter submits from any cursor position. A hotkey that is one of these Ctrl keys does nothing here.

expecto drops every other special key as a whole, such as Up (there is no query history). If it processed them byte by byte, their leading ESC would cancel the query and the rest would leak to the child.

expecto draws the prompt inline at the cursor. To move right, it prints the characters again, so the terminal handles line wrapping. To move left, it computes the position from display widths. This is an accepted approximation: it ignores the cell left empty when a wide character does not fit at the right margin.

A line whose first character is `/` is a slash command (§7) and has a color of its own, so the user can see before pressing Enter who will receive the line.

Submitting writes no newline. The line break comes from the echo of the Enter that expecto sends to the child, or from expecto itself when it sends none (`Execution.md` §3).

## 4. Screen capture

The LLM receives clean text from an emulated screen with scrollback, not raw bytes. expecto decodes UTF-8 across reads so a character split between two reads does not look garbled to the LLM.

Before the emulator gets the output, expecto removes the control sequences that the emulator would mistake for text, such as `ESC [ = 5 u`, which fish sends at each prompt. It recognizes them by their general form, not from a list, so sequences it does not know are covered too. The user's terminal still gets the output unchanged.

"New output" since a given moment means the lines that have scrolled off and the visible rows that have changed since then, excluding rows that were above the cursor at that moment and have only moved up. After a screen clear, it is the entire visible screen.

## 5. Display during execution

expecto shows the echo of an injected command in its own color. The color goes only to the user's terminal, never into the captured screen. expecto resets it after the echoed Enter, or at the latest when the wait for output ends. A shell that colors its own echo may override it.

While showing the spinner, a confirmation, or the final answer, expecto stops reading the child's output so the two cannot mix. The output waits in the kernel, and the child blocks if the buffer fills; an in-memory buffer would need a size limit and a flush policy.

expecto erases the spinner before it shows anything else, but only its own cell, because a full-screen program has text below the cursor. It never erases streamed text, which may have scrolled the screen and made the saved cursor position unreliable. An interrupted answer therefore stays on the screen.

## 6. expecto's own messages

Each message from expecto begins with a symbol that sets its color. It starts at the left edge, on a new line if the cursor is in the middle of one.

| symbol | meaning | colored part |
|:--|:--|:--|
| `▸` | what the agent is about to do | the whole line |
| `●` | a notice or a result | the symbol only; the rest has the color `text` |
| `!` | a risk, a warning, or an error | the whole line |

Notices are frequent and can be long, and a colored block of text would draw more attention than they deserve. The default colors are ANSI colors rather than RGB values, so they follow the terminal's theme.

The LLM's final answer has no symbol because the agent is speaking, not expecto. It also starts at the left edge, between two horizontal rules as wide as the terminal. LLMs tend to write Markdown, so expecto renders the most common marks:

- Text between `**` marks is bold, and text between backticks has the color `code`. The marks are removed.
- Headings are bold but keep their `#` marks, which indicate the level.
- Everything else, including fenced code blocks, stays as it is.

Because the answer is streamed, expecto holds back a heading until the end of its line, and an opening mark until its closing mark or the end of the line. It shows a mark without a counterpart literally, as in `src/**/*.py`.

Messages at the start and the end of the session go to stderr. They appear mixed with the output of the outer shell, so `expecto:` follows the symbol. When stderr is not a terminal, expecto omits the symbol and the colors to keep logs clean.

## 7. Slash commands

A slash command, `/name [arguments]`, is addressed to expecto, not to the agent. Only the first character of the line decides, because a simple rule is easy to predict. A query that begins with a path therefore needs a leading space. expecto never passes an unknown command on to the LLM, so a typo costs nothing, and the error message explains the leading space.

A slash command runs as an execution, so Ctrl-C cancels it and it may wait, as `/compact` does for the LLM. It also ends like an execution in which expecto typed nothing (`Execution.md` §3).

The LLMs see neither the command nor its result. The agent cannot run a slash command, because the keys it types reach only the child.

Changes made with `/model` and `/effort` last for the session; expecto does not write them to `config.toml`. The conversation continues with the new model, but the endpoint, the API key, and `context_window` stay the same. expecto does not check the model name, because not every backend can list its models. A wrong name makes the next query fail with an API error.

`/usage` adds up the token counts that the backend reports. A request that ends early, because of Ctrl-C or a timeout, has no count and is missing from the sum.

`/dump` saves the body of a Chat Completions request as JSON: the model, the messages, the tools or the answer schema, and the other parameters.

- For the agent, it is the conversation so far. The next query adds one message to it, which also carries the summary if the conversation has just been compacted.
- For the judge, it is the request of the last review. The events since then are not in it yet.

The file has mode 0600, because the messages contain what was on the screen. Without a path, its name is made from the role and the time. A relative path starts at the directory where expecto was started, since expecto does not know the current directory of the shell, so the message shows the full path. expecto never overwrites a file, because a typo in the path could destroy one.

`Conversation.md` describes `/compact` and `/clear`, `MCP.md` describes `/mcps`, and `Skills.md` describes `/skills`.
