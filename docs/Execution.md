# The execution loop

## 1. Loop

The LLM calls a tool, expecto runs it and returns the result, and the loop repeats until a response contains no tool call. That response is the final answer. It is plain text so expecto can stream it.

The loop has no step limit: long tasks are normal, a step count is a poor sign of a runaway, and the user watches with Ctrl-C at hand.

expecto uses the Chat Completions API because compatible backends support the Responses API poorly. It requests one tool call per response so the LLM reviews each result before acting. expecto returns LLM mistakes, such as invalid arguments or an unknown tool or key, as error results and never aborts the loop.

## 2. Terminal tools

- `run_command` types one command followed by Enter, then returns the new output.
- `send_keys` types raw keys for interactive prompts, full-screen programs, and interrupts, then returns the visible screen and cursor position because position matters more than new output in such programs.
- `wait` types nothing. It waits for the command that is still running, then returns the output since the last result (§4).

Commands and keys are reviewed before they are typed (`Safeguard.md`).

See `Skills.md` for `load_skill` and `MCP.md` for MCP tools.

`send_keys` takes special keys as `<CR>`, `<Esc>`, or `<C-c>`, and a literal `<` as `<lt>`. expecto types a line break in the text as Enter because a bare LF is Ctrl-J, which programs bind differently: emacs indents, nano justifies. It types backslash escapes literally so `printf 'a\n'` arrives intact. An unescaped `<` almost always produces an error, which the LLM can correct.

`type_interval_ms` makes typing visible key by key. expecto always writes a special key in one piece, because a program would read the ESC at the start of `<Up>`, for example, as the Esc key. Typing time does not count toward `settle_timeout_ms`.

## 3. Prompts before and after an execution

The query is drawn on the shell's prompt line (`Terminal.md`), so a command typed right away would follow the query text instead of a prompt. expecto sends Enter before the first `run_command` of an execution to get a fresh prompt (the nudge).

expecto does not send it when the user submits the query: the terminal may show a full-screen program that Enter could damage, and the LLM must first see the terminal as it is. Once the LLM calls `send_keys`, expecto no longer sends it in this execution, because the LLM is then driving the program on the terminal.

At the end of an execution, expecto sends Enter once more to leave the user at a fresh prompt. Enter could also accept the default of a question such as `[confirm]`, so expecto sends it only in these cases, depending on the shell state (§4), and never to a full-screen program:

| shell state | Enter at the end |
|:--|:--|
| `READY` | always |
| `INIT` | only if expecto typed something, the LLM gave a final answer, and the user did not decline what it wanted to type last: the LLM is unlikely to finish while a question is open, but the user may have declined the answer to one |
| `RUNNING` | never |

A network device therefore shows no new prompt after an answer for which expecto typed nothing. The user may have asked about a question that is waiting on the screen, and expecto cannot tell it from a prompt.

Before either Enter, expecto deletes any text left on the command line, so that Enter does not run it. The text may come from the user or from `send_keys`. expecto does this with Ctrl-E, a space, and Ctrl-U: in bash, Ctrl-U deletes only what is before the cursor and rings the bell if there is nothing to delete. When the last key sent to the child was Enter or Ctrl-C, the line is empty, and expecto sends only Enter.

## 4. Completion detection

After typing, expecto waits until the command finishes or needs input. It never looks at what the output says, because a pattern for prompts or questions could not cover every shell and device. It uses three signs instead.

- **Bracketed paste.** bash (5.1 and later), zsh, and fish turn this mode on while they read a command line and off before they run it, because the program they start would not understand it. (Its actual purpose is to have the terminal mark pasted text, so that the shell does not run pasted lines at once.) The sequences pass through ssh like any other output, so this also works for a remote shell.
- **Silence.** No output for `settle_ms`.
- **The cursor's row.** A prompt or a question leaves text on it. After Enter, a command that is still working usually leaves it empty.

A shell turns bracketed paste on with `ESC[?2004h` and off with `ESC[?2004l`. For `sleep 2`, it sends:

```
ESC[?2004h$ sleep 2     the shell is reading a command line
ESC[?2004l              Enter was typed: the shell is running the command
                        (no output for 2 seconds)
ESC[?2004h$             the command finished: the shell is reading the next line
```

These sequences give the state of the shell:

| state | meaning |
|:--|:--|
| `INIT` | expecto typed something, and the shell has reported nothing since |
| `RUNNING` | `ESC[?2004l` arrived: a command is running |
| `READY` | `ESC[?2004h` arrived: the shell is reading input again |

A network device or an old shell reports nothing, so the state stays `INIT` even after a command finishes.

expecto checks these conditions in order each time the output pauses:

| condition | result |
|:--|:--|
| a full-screen program is shown (on the alternate screen) | settled |
| the state is `READY` | finished |
| the cursor's row has text, and the state is `RUNNING` | not finished: it is probably asking for input |
| the cursor's row has text, and the state is `INIT` | settled |
| the cursor's row is empty | keep waiting |

"Settled" means that expecto cannot tell whether the command finished. The check for a full-screen program comes first because editors turn bracketed paste on as well. A Python REPL also looks like a shell here, which is right: it is ready for the next line.

A pause is `settle_ms` long, but only 100 ms in the state `READY`, where just the rest of the prompt can follow.

After `settle_timeout_ms`, expecto stops waiting, and the result is "not finished". This is not an error, because builds and downloads routinely take longer.

When the result is "not finished", expecto adds a note to the output, and the LLM decides whether to `wait`, answer with `send_keys`, or interrupt. `wait` ignores text that was already on the cursor's row until there is new output. Otherwise it would return at once, again and again, for a program that stopped in the middle of a line.

Two cases still go wrong:

- On a device, a command that stops in the middle of a line, as in `Copying... 50%`, looks like a prompt. The description of `wait` tells the LLM to use it when the output looks incomplete.
- A cursor left on an empty row, for example by a log message that a device prints after its prompt, costs a wait of `settle_timeout_ms`.

At the start of a query, expecto also waits for the output to pause before it captures the screen. This wait uses silence only, because expecto has typed nothing.

## 5. Result size

Without a cap, one `cat` of a large file could overflow the context window in the middle of a query, before compaction can run. expecto therefore cuts the results of terminal tools, MCP tools, and skills from MCP servers to `tool_output_max_percent` of `context_window`, estimating 4 characters per token. The default of 4% is close to what Codex CLI and Claude Code allow.

The cut keeps the beginning and the end, where the first errors and final state are, and adds a note for the LLM.

## 6. Interrupts

Ctrl-C cancels the execution at any point, including during a confirmation, restores the display, and shows `● interrupted`. If the execution has typed a command or keys, Ctrl-C also goes to the child, which then shows a prompt itself. expecto cannot always tell whether a command is still running (§4), and Ctrl-C at an idle shell prompt is harmless. If the execution only used `wait`, the command is the user's own, so expecto leaves it running.

expecto discards all other keys pressed during an execution, except responses to a confirmation (`Safeguard.md` and `Skills.md`).

An error that the LLM cannot correct, such as an API error, ends the execution with `! Error: ...`.

## 7. System prompt

The system prompt is fixed at startup (`Conversation.md`). It consists of the base prompt, the catalog of the user's skills, the catalog of skills from MCP servers, a note on MCP tools, and the user's `AGENTS.md`, in this order.

expecto introduces `AGENTS.md` as an addition that does not override the rules for using the tools.
