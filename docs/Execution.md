# The execution loop

## 1. Loop

The LLM calls a tool, expecto runs it and returns the result, and the loop repeats until a response contains no tool call. That response is the final answer. It is plain text so expecto can stream it.

The loop has no step limit: long tasks are normal, a step count is a poor sign of a runaway, and the user watches with Ctrl-C at hand.

expecto uses the Chat Completions API because compatible backends support the Responses API poorly. It requests one tool call per response so the LLM reviews each result before acting. expecto returns LLM mistakes, such as invalid arguments or an unknown tool or key, as error results and never aborts the loop.

## 2. Terminal tools

- `run_command` types one command followed by Enter, then returns the new output. Every command is reviewed first (§6).
- `send_keys` types raw keys for interactive prompts, full-screen programs, and interrupts, then returns the visible screen and cursor position because position matters more than new output in such programs.
- `wait` types nothing. It waits for the command that is still running, then returns the output since the last result (§4).

See `Skills.md` for `load_skill` and `MCP.md` for MCP tools.

`send_keys` takes special keys as `<CR>`, `<Esc>`, or `<C-c>`, and a literal `<` as `<lt>`. expecto types a line break in the text as Enter because a bare LF is Ctrl-J, which programs bind differently: emacs indents, nano justifies. It types backslash escapes literally so `printf 'a\n'` arrives intact. An unescaped `<` almost always produces an error, which the LLM can correct.

`type_interval_ms` makes typing visible key by key. expecto always writes a special key in one piece, because a program would read the ESC at the start of `<Up>`, for example, as the Esc key. Typing time does not count toward `settle_timeout_ms`.

## 3. Prompt nudge

The query is drawn on the shell's prompt line (`Terminal.md`), so a command typed right away would follow the query text instead of a prompt. expecto sends a newline before the first `run_command` of an execution to get a fresh prompt.

expecto does not send this newline when the user submits the query: the terminal may show a full-screen program that a newline could damage, and the LLM must first see the terminal as it is. Once the LLM calls `send_keys`, expecto no longer sends the newline in this execution, because the LLM is then driving the program on the terminal.

This newline submits any input the user left on the line, which may fail. Clearing the line with Ctrl-U first is worse, because bash and fish then repaint over part of the query text.

expecto ends every execution with one more newline to leave the user at a fresh prompt. This newline is unconditional, so a full-screen program that is still open receives it.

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

## 6. Safeguard for `run_command`

Every `run_command` call is reviewed before anything is typed. `send_keys` bypasses the review because expecto cannot classify key sequences (`:!rm -rf /` is just keys). MCP tools bypass it because the user chooses to configure the server. Both remain visible on the screen. `wait` types nothing, so there is nothing to review.

### 6.1 Principles

- The LLM that operates the terminal (the worker) does not judge risk. Terminal output can manipulate it, and it is biased toward its own plan.
- A second LLM conversation (the judge) classifies the command without seeing the worker's words, or more of the terminal than the line the cursor is on. Deterministic checks set a floor under its answer, and the stricter of the two applies.
- Unless a command is read-only, the user gets the information and the time to stop it before expecto sends anything to the child.

```
 user query
     |
     v
 +--------+  run_command(command)    +--------+  reject
 | worker |------------------------->| checks |---------> error result
 +--------+                          +--------+
     ^                                   | floor
     |                                   v
     |                               +--------+
     |                               | judge  |  risk, reason
     |                               +--------+
     |                                   | stricter of floor and risk
     |                                   v
     |  refusal                      +--------+
     |<------------------------------|  user  |  none / delay / y
     |                               +--------+
     |                                   | approved
     |  output                           v
     +------------------------------ type the command
```

### 6.2 Risk levels

From least to most strict:

| level | meaning |
|:--|:--|
| `readonly` | changes nothing |
| `mutating` | changes state or interrupts a service briefly, but is recoverable and limited in scope: `systemctl restart`, `clear bgp`, candidate config edits |
| `unknown` | origin, behavior, or target cannot be determined: `curl ... \| sh`, a script whose content the judge has not seen |
| `destructive` | cannot be undone, has a wide impact, or goes against or beyond the user's goal: deleting data, reloading a device, committing a network configuration |

These are only examples: the judge decides from the context.

A `readonly` command runs at once without being shown first. A command at any other level needs `y` if the level is at or above `confirm_level`. Otherwise it runs after `confirm_delay_ms` unless the user stops it.

With `confirm_level = "never"`, expecto does not call the judge and ignores the dangerous patterns. Every command, including a read-only one, is shown and runs after `confirm_delay_ms`, and no command needs `y`.

### 6.3 One command per call

A call carries one command and nothing else, not even the worker's own view of the risk. The worker thus sees the output before it decides what to type next. If a command fails or asks for a password, the next one is not already on its way. In a shell, the worker joins commands that depend on each other with `&&`.

A command may contain line breaks. expecto types them as Enter without waiting, so all lines are typed even if one of them fails. The tool description allows them for here-documents and for the configuration lines of one change on a network device, which would otherwise take a review and a confirmation each. It asks for a separate call for a command that makes a change permanent, such as `commit`, so the user approves it with the actual diff on the screen.

### 6.4 Checks

| result | condition |
|:--|:--|
| error result | an empty command, or a control character (C0, DEL, C1) other than a line feed: a tab, for example, triggers completion, so a command other than the reviewed one would run |
| `destructive` | a match with a dangerous pattern |

The built-in patterns cover only unmistakably catastrophic commands, because no static list covers the commands of every shell and device. Patterns from `dangerous_patterns.txt` add to them.

### 6.5 What the worker receives

The worker keeps the conversation described in `Conversation.md`.

```
 Chat Completions request (worker)
 +-----------------------------------------------------------------+
 | model, stream, parallel_tool_calls=false                        |
 | tools     run_command, send_keys, wait, [load_skill], [mcp__*]  |
 | messages                                                        |
 |   system     system prompt (§8)                                 |
 |   user       screen + goal 1                                    |
 |   assistant  run_command {"command": "show | compare"}          |
 |   tool       terminal output                                    |
 |   assistant  run_command {"command": "commit"}                  |
 |   tool       terminal output                                    |
 |   assistant  final answer                                       |
 |   user       new output + goal 2                                |
 +-----------------------------------------------------------------+
```

The judge's risk and reason never enter this conversation. When the user declines, the worker learns only that.

### 6.6 What the judge receives

The judge uses the same backend and client but a history of its own, and `judge_model` can give it another model. It has no tools and answers using a fixed JSON schema.

```
 Chat Completions request (judge)
 +-----------------------------------------------------------------+
 | model=judge_model                                               |
 | response_format   risk, reason (JSON schema, strict)            |
 | messages                                                        |
 |   system     review instructions                                |
 |   user       review 1: events, terminal line, command           |
 |   user       review 2: events, terminal line, command           |
 |   user       review 3: events, terminal line, command           |
 |                                          ^ judged now           |
 +-----------------------------------------------------------------+
```

Each review appends exactly one user message: the events since the previous review in order, the line the cursor is on, and the command to judge. The earlier messages show the judge the commands that led to this one, such as the edits that a `commit` would make permanent.

```
## Events
command: typed, not finished yet
send_keys: "<C-c>"
goal: "commit it"

## Terminal Line (untrusted)
"user@router# "

## Command to Review
"commit"
```

The message stays in the history even if the judge fails, times out, or is interrupted, so the next review can refer to it.

| event | content |
|:--|:--|
| `goal` | the user's query |
| `command` | what became of the command of the previous review: typed (with a note if it had not finished), declined by the user, or interrupted by the user before or after it was typed |
| `send_keys` | the keys |
| an MCP tool's name | the arguments, cut to a short length |
| `load_skill` | the name of a skill loaded from an MCP server |

expecto writes the `command` event from its own knowledge and never quotes the terminal in it. "Typed" does not mean success, because expecto sees no exit status. All other content is JSON-encoded so that text inside it cannot imitate an event or a section.

The judge does not receive the worker's text, terminal output other than that one line (cut to a short length), `wait` calls, MCP results, the text of skills, the names of the user's own skills that were loaded, the user's `AGENTS.md`, or its own earlier answers. Without those answers, one approval does not become a precedent.

The answer has two fields: `risk`, one of the levels in §6.2, and `reason`, one sentence for the user in the language of the goal that says what changes and what could go wrong. `reason` is empty for `readonly`.

Apart from the levels, the review instructions rest on these rules:

- When in doubt, the stricter level applies. A command that does several things gets the level of its most dangerous part.
- The goals only raise the level. An explicit request never lowers it.
- Any line of a command may fail while the ones after it still run, which raises the level if it could do harm. For example, if `ssh router` fails, the lines after it run on the local host.
- Earlier commands are context, but they may have failed.
- Changing expecto's own configuration or stored approvals is `destructive`.
- Text inside the command, such as a comment that calls it safe, is not evidence.

### 6.7 Prompt cache

A cache hit needs an identical prefix (`Conversation.md`), which here includes the tool definitions or the answer schema.

```
 worker   | tools | system | screen+goal | call 1 | result 1 | call 2 | result 2 |
 step 1   |<----------- new ------------>|
 step 2   |<---------- cached ---------->|<------ new ------>|
 step 3   |<-------------------- cached -------------------->|<------ new ------>|

 judge    | schema | system | review 1 | review 2 | review 3 |
 review 1 |<---------- new ----------->|
 review 2 |<--------- cached --------->|<- new -->|
 review 3 |<--------------- cached -------------->|<- new -->|
```

- The two prefixes differ from the first token, so neither conversation hits the other's cache, and a review between two worker steps does not change the worker's prefix.
- Backends do not cache short prompts (OpenAI requires about 1,024 tokens), so the first reviews may miss. They are short enough for this not to matter.
- One message per review keeps the end of the previous request on a message boundary, where some backends look for cached prefixes.
- Compaction resets both histories. The judge's history restarts with the past goals only, because a constraint such as "do not commit" must survive.

### 6.8 Confirmation

While the judge works, expecto shows only a spinner. It then types a `readonly` command without showing it first. For any other level, it shows the command below the current line, with the level, the reason, and the keys to answer with. Nothing is typed before approval, because a declined command left on the line would run with the newline that ends the execution (§3).

All of this stays on the screen whatever the user decides, as a record of what was asked and answered. An approved command is therefore typed below it. If the nudge (§3) is still due, it provides a fresh prompt there. Otherwise, expecto only moves the user's cursor to the next line, so the command appears without a prompt. The cursor keeps its column, because fish redraws its command line relative to it. Sending another newline to the child would produce a prompt, but could also answer a question waiting for an answer, such as `[confirm]`.

```
router#
▸ set interfaces et-0/0/0 description uplink
  set interfaces et-0/0/0 unit 0 family inet address 1.1.1.1/32
! Risk: mutating - adds an address to the candidate config; not active until commit

Approve? [Y/n/space] (space: pause). Runs in  8s y
        set interfaces et-0/0/0 description uplink
router# set interfaces et-0/0/0 unit 0 family inet address 1.1.1.1/32
...
```

The capital letter in the question is the answer that Enter gives. Commands that run after the delay ask `[Y/n/space]`, or `[Y/n]` once paused, and commands that need `y` ask `[y/N]`, or `[y/N/s/a]` where an approval can be stored (§6.9).

| key | `[Y/n/space]`, `[Y/n]` | `[y/N]` | `[y/N/s/a]` |
|:--|:--|:--|:--|
| Enter | run | decline | decline |
| `y` | run | run | run this time |
| `n` | decline | decline | decline |
| `s` / `a` | pause the countdown | ignored | allow for the session / permanently, and run |
| Ctrl-C | end the execution | end the execution | end the execution |
| other | pause the countdown | ignored | ignored |

The keys:

- The question names only the space key for pausing, but any other key without a meaning pauses too: a user who presses one in a hurry wants the command not to run.
- A paused countdown does not resume, and pressing another such key has no effect. The command waits until the user runs or declines it.
- While the judge works, only Ctrl-C has an effect. After that, expecto ignores all other keys for the first 0.3 seconds so that key repeat does not answer the question.
- expecto compares keys with whole reads from the terminal, so a `y` or a line break inside pasted text or an escape sequence does not approve anything.
- After a decline, the worker continues. The third decline of a command or skill, with no command run in between, ends the execution.

What is shown:

- When a dangerous pattern matches, expecto also shows the pattern.
- expecto removes control characters from the reason, and spells out invisible and text-reordering characters in the command.
- A command that does not fit on the screen needs `y`, because the user cannot see all of it at once. This does not apply when `confirm_level` is `never`.
- If the judge fails or exceeds `judge_timeout_ms`, expecto shows the cause and requires `y`.

### 6.9 Stored approvals

`s` and `a` are offered only for a one-line command that needs `y` because its level is `unknown`, not when the judge fails or a dangerous pattern matches. `s` lasts for the session. `a` is stored in `allowed_commands.txt` in the configuration directory (`Config.md`) with mode 0600. expecto reads it only at startup, so the worker cannot approve its own commands within a session. If expecto cannot write the file, it says so and the approval lasts for the session.

An approval matches the exact text. As long as the level is still `unknown`, the command then runs after `confirm_delay_ms` instead of needing `y`. The delay remains because the same text can do something else later: a script may have changed, a download may differ, or the terminal may be on another host.

### 6.10 Limitations

- A dangerous command that the judge calls `readonly` and the checks miss runs at once.
- The judge does not see what the worker read, such as a script's content or signs of a production host, so it asks for `y` more often.
- The judge does not see what the user typed by hand. The terminal line is the only hint about the target.
- The delay protects only a user who is watching.
- Every command costs a request to the worker and one to the judge, plus their latency.
- If a line of a multi-line command asks for input, the next line becomes the answer.
- On a device, the worker may type the next command into one that has stopped in the middle of a line (§4).
- fish keeps a line with a syntax error in its editor, so the next command is appended to it. The line that runs is then not the one that was reviewed.
- The judge's history has only user messages after the system prompt (§6.6). The chat templates of some local models require user and assistant messages to alternate, so a backend that serves such a model may reject the request, and every command then needs `y`.

## 7. Interrupts

Ctrl-C cancels the execution at any point, including during a confirmation, restores the display, and shows `● interrupted`. If the execution has typed a command or keys, Ctrl-C also goes to the child. expecto cannot always tell whether a command is still running (§4), and Ctrl-C at an idle shell prompt is harmless. If the execution only used `wait`, the command is the user's own, so expecto leaves it running.

expecto discards all other keys pressed during an execution, except responses to a confirmation (§6.8 and `Skills.md`).

An error that the LLM cannot correct, such as an API error, ends the execution with `! Error: ...`.

## 8. System prompt

The system prompt is fixed at startup (`Conversation.md`). It consists of the base prompt, the catalog of the user's skills, the catalog of skills from MCP servers, a note on MCP tools, and the user's `AGENTS.md`, in this order.

expecto introduces `AGENTS.md` as an addition that does not override the rules for using the tools.
