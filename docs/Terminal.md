# Terminal input and display

## 1. Hotkey under encoded keyboards

Programs such as vim and fish 4.x enable modifyOtherKeys or the kitty keyboard protocol. The terminal then sends Ctrl-/ as an escape sequence instead of the byte 0x1F, so a plain byte comparison misses the hotkey. expecto rewrites the encoded form of the keys it claims to the legacy byte and forwards everything else unchanged.

expecto claims the hotkey in every state, because the child never receives it. It claims Ctrl-C and Esc, which the kitty protocol also encodes, only in query and executing, and the Ctrl keys that edit the query only in query, where input is withheld from the child anyway. Rewriting them in passthrough would hand the child the legacy byte it asks the terminal not to send.

Because the encoding names the unmodified key, every key that yields the same control byte matches: Ctrl-/, Ctrl-_, and Ctrl-7 for 0x1F. The user may also hold Shift, because the keyboard layout decides whether `/` or `_` needs it, but not Alt or Super.

expecto does not recognize a sequence split across two reads. Waiting for the rest would delay a bare Esc that the program on the terminal needs immediately.

## 2. Terminal responses

A child may query the terminal and stop processing input until the reply arrives; fish 4.x does this at every prompt. In query and executing states, while withholding input, expecto extracts these replies and forwards them; otherwise, an injected command would never run.

Only sequences that keyboards do not send count as replies: CSI reports such as cursor position and device attributes, and all OSC and DCS strings. expecto handles arrow and function keys as keys. F3 is an accepted exception and can reach the child, because some terminals encode it exactly like a cursor position report.

expecto treats a lone ESC at the end of a read as the Esc key. It holds a longer incomplete sequence because replies can split across reads, and forwards it to the child if it remains incomplete when execution ends.

## 3. Query line

The query is a one-line editor supporting arrows, Home/End, Delete, and Ctrl-A/E/B/F; Enter submits from any cursor position. If the hotkey is one of these Ctrl keys, the hotkey wins and does nothing here.

expecto drops every other special key as a whole, such as Up (there is no query history). Processing them byte by byte would let their leading ESC cancel the query and leak the rest to the child.

expecto draws the prompt inline at the cursor. Moving right re-echoes the characters so the terminal handles line wrapping. Moving left computes cursor motion from display widths and ignores a wide character wrapped early at the right margin, an accepted approximation.

A line whose first character is `/` is a slash command (§7) and has a color of its own, so the user can see before pressing Enter who will receive the line.

Submitting writes no newline. The line break comes from the echo of the prompt nudge or the newline that ends execution (`Execution.md`).

## 4. Screen capture

The LLM receives clean text from an emulated screen with scrollback, not raw bytes. expecto decodes UTF-8 across reads so a character split between two reads does not look garbled to the LLM.

"New output" since a given moment means the lines scrolled off since then plus the visible rows changed since then, excluding rows already above the cursor. After a screen clear, it is the entire visible screen.

## 5. Display during execution

expecto shows the echo of an injected command in its own color. The color goes only to the user's terminal, never into the captured screen. expecto resets it after the echoed Enter, or at the latest when the wait for output ends. A shell that colors its own echo may override it.

While showing the spinner or streaming the final answer, expecto stops reading the child's output so the two cannot mix. The output waits in the kernel, and the child blocks if the buffer fills; an in-memory buffer would need a size limit and a flush policy.

expecto erases the spinner once, when the answer starts streaming. It erases nothing after that, because streamed text may scroll the screen and make the saved cursor position unreliable. An interrupted answer therefore stays on the screen.

## 6. expecto's own messages

Each message from expecto begins with a symbol: `▸` for what the agent is about to do, `●` for a notice or a result, and `!` for a risk, a warning, or an error. It always starts at the left edge, so expecto moves to a new line first when the cursor is in the middle of a line. The LLM's final answer has no symbol because the agent is speaking, not expecto. It appears between two horizontal rules as wide as the terminal, starting at the left edge as well. LLMs tend to write Markdown, so expecto shows text between `**` marks in bold and text between backticks in the color `code`, without the marks. It also shows headings in bold, but keeps their `#` marks, which indicate the level. It holds back an opening mark or a heading until the closing mark or the end of the line arrives, and shows a mark without a counterpart literally, as in `src/**/*.py`. Other Markdown, including fenced code blocks, stays as it is. The color of a message depends on its symbol and covers the whole line, except in a notice, where only the `●` uses that color and the rest uses `text`. Notices are frequent and can be long, and a colored block of text would draw more attention than they deserve. The defaults are ANSI colors rather than RGB values, so they follow the terminal's theme.

Messages at the start and the end of the session go to stderr. They appear mixed with the output of the outer shell, so `expecto:` follows the symbol. When stderr is not a terminal, expecto writes them as plain text without the symbol so logs stay free of escape sequences.

## 7. Slash commands

A slash command, `/name [arguments]`, is addressed to expecto, not to the agent. Only the first character of the line decides, because a simple rule is easy to predict. A query that begins with a path therefore needs a leading space. expecto never passes an unknown command on to the LLM, so a typo costs nothing, and the error message explains the leading space.

A slash command runs as an execution, so Ctrl-C cancels it and it may wait (for example, for the LLM). It also ends like an execution, with a newline to the child for a fresh prompt. That newline submits any input left on the child's command line.

The LLMs see neither the command nor its result. The agent cannot run a slash command, because the keys it types reach only the child.

Changes made with `/model` and `/effort` last for the session; expecto does not write them to `config.toml`. The conversation continues with the new model, but the endpoint, the API key, and `context_window` stay the same. expecto does not check the model name, because not every backend can list its models. A wrong name makes the next query fail with an API error.

`/usage` adds up the token counts that the backend reports. A request that ends early, because of Ctrl-C or a timeout, has no count and is missing from the sum.
