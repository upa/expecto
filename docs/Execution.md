# Execution loop

An execution fulfills one query. This document describes the loop between the agent and the terminal: what the agent can do, how expecto notices that a command has finished, and how an execution begins and ends on the terminal. [Design.md](Design.md) introduces the terms.

## Loop

Before the first request, expecto waits until the terminal is silent, but at most for the time set by `settle_timeout_ms` (`README.md` lists the settings), so that the agent sees a stable screen. It then sends the conversation to the agent. If the response contains a tool call, expecto carries it out, adds the result to the conversation, and sends the conversation again. A response without a tool call is the final answer and ends the execution. An execution also ends when the user presses Ctrl-C, when the user declines three times in a row ([Safeguard.md](Safeguard.md#confirmation)), or when a request to the LLM fails.

- **One tool call at a time.** expecto asks the LLM for at most one call per response, so the agent sees the result of each command before it decides on the next one.
- **Mistakes of the agent do not end the execution.** The result of a call with invalid arguments, for example, is an error message, and the agent can correct itself.
- **There is no limit on the number of steps.** Long tasks are normal, and a high step count does not mean something is wrong. The user watches and can press Ctrl-C.
- **expecto uses the Chat Completions API**, because it is the one that OpenAI-compatible backends support best.

Text that the agent sends alongside a tool call is shown like an answer.

## Terminal tools

| tool | what expecto does | what the agent gets |
|:--|:--|:--|
| `run_command` | types one command and Enter | the new output |
| `send_keys` | types keys, including special ones such as Esc | the visible screen and the position of the cursor |
| `wait` | types nothing, and waits for a command that is still running | the output since the last result |

`run_command` is for a shell or the command line of a device. `send_keys` is for everything else: answering a question, working in an editor or a pager, or interrupting a command. In these cases, the whole screen tells the agent more than the latest changes do.

The agent has further tools for skills and MCP servers ([Extensions.md](Extensions.md)).

The safeguard decides whether commands and keys may be typed ([Safeguard.md](Safeguard.md)). expecto then types them one key after another, so that the user can follow. expecto writes a special key such as Up in a single write, because splitting it would make a program read the first byte as Esc.

## Completion detection

After typing, expecto has to decide when to give the output to the agent. A terminal has no signal for "the command has finished". expecto does not search the output for prompts or questions, because no set of patterns would cover every shell and device. It combines three signs that do not depend on the content:

- **Silence.** There has been no output for a short time (`settle_ms`).
- **The row of the cursor.** A prompt or a question leaves text on the row where the cursor waits. A command that is still working usually leaves this row empty.
- **Reports of the shell.** Current versions of bash, zsh, and fish turn on a terminal mode called bracketed paste while they read a command line, and turn it off before they run the command. The mode exists for another purpose, handling pasted text, but it shows expecto what the shell is doing. The report is part of the output, so it also arrives from a remote shell over `ssh`.

From these reports, expecto keeps the state of the shell:

| state | meaning | set when |
|:--|:--|:--|
| `INIT` | The shell has reported nothing since the last input. | the session starts; expecto types a command; expecto types keys while the state is `READY` |
| `READY` | The shell is reading a command line. | the shell turns bracketed paste on (`ESC [ ? 2004 h`) |
| `RUNNING` | The shell is running a command. | the shell turns bracketed paste off (`ESC [ ? 2004 l`) |

Network devices and old shells report nothing, so the state stays `INIT` after expecto has typed a command there.

Another set of control sequences, OSC 133, could serve the same purpose. With it, a shell marks the start of its prompt (`ESC ] 133 ; A`), the start of a command (`ESC ] 133 ; C`), and the end of the command with its exit status (`ESC ] 133 ; D ; <status>`). expecto uses bracketed paste instead because fewer shells send OSC 133: recent versions of fish do so by default, but bash and zsh only if the user has configured them to.

Waiting ends with one of three results:

| result | meaning |
|:--|:--|
| `FINISHED` | The command has finished. |
| `SETTLED` | There is no more output, but expecto cannot tell whether the command has finished. |
| `UNFINISHED` | The command has not finished. expecto adds a note about this to the output for the agent. |

Each time the output falls silent, expecto checks the following conditions in this order:

| condition | result |
|:--|:--|
| A full-screen program is shown. | `SETTLED` |
| The state is `READY`. | `FINISHED` |
| The row of the cursor has text, and the state is `RUNNING`. | `UNFINISHED`: the command is probably asking for input. |
| The row of the cursor has text, and the state is `INIT`. | `SETTLED` |
| The row of the cursor is empty. | none; expecto keeps waiting |

The full-screen program comes first because editors use bracketed paste too, and would set the state to `READY`.

expecto stops waiting after `settle_timeout_ms`, and the result is `UNFINISHED`. Reaching this limit is normal and not an error, because builds and downloads take a long time. The agent then decides whether to call `wait`, answer a question, or interrupt the command.

`wait` types nothing, so the text on the row of the cursor may be old and say nothing about the command. Until there is new output, `wait` ends early only if the state is `READY`. Otherwise `wait` would return at once, again and again, for a program that has paused in the middle of a line.

expecto can be wrong in these cases:

- The state is `INIT`, and a command pauses in the middle of a line. Such a command, for example one that shows `Copying... 50%`, looks finished. The agent is told to call `wait` if the output looks incomplete. If the agent types the next command instead, that command goes to the one that is still running.
- The state is `INIT`, and the cursor stays on an empty row, for example because a device printed a log message after its prompt. expecto then waits until `settle_timeout_ms`.
- The user has started `ssh` to a network device by hand. The local shell has set the state to `RUNNING`, and the state stays so until the agent runs its first command. Until then, expecto takes the prompt of the device for a question.

## Enter before and after an execution

expecto presses Enter on its own at two moments, both to get a fresh prompt from the shell.

**Before the first command.** On the user's terminal, the query stands after the shell's prompt. A command typed there would appear after the text of the query. expecto therefore presses Enter before the first `run_command`. It does not do so when the user submits the query: a full-screen program may be running, and the agent must first see the terminal as it is. If the agent starts with `send_keys`, expecto leaves out this Enter, because the agent is then operating a program. expecto does not check whether a question is open. It relies on the agent, which has seen the screen, to answer a question with `send_keys`.

**After the execution.** The user should find a fresh prompt below the answer. Sending Enter here is risky, because it could confirm an open question, such as `Proceed with reload? [confirm]` on a router. expecto therefore presses Enter only if a waiting question is unlikely:

- A full-screen program is shown, or the state of the shell is `RUNNING`: never.
- The state is `READY`: always.
- The state is `INIT`: only if expecto has typed something, the agent has given a final answer, and the user has declined nothing since the last command or rated keys were typed. The agent is unlikely to finish while a question is open. If the user declined, however, the declined command or keys may have been the answer to that question.

The command line may contain text left by the user or by `send_keys`. Because Enter would run that text, expecto deletes it first by typing Ctrl-E, a space, and Ctrl-U: bash deletes only text before the cursor and rings the bell if the line is empty.

## Interrupts

Ctrl-C cancels the execution at any point, including during a confirmation. If the execution has typed anything, expecto passes the Ctrl-C on to the child, because a command of the agent may still be running. If the execution has not typed anything, a running command is the user's own, and expecto leaves it alone.

If Ctrl-C interrupts a tool call, the result of the call says so and contains any output up to that point. The agent learns of it with the next query. If Ctrl-C interrupts the agent while it is thinking or answering, the conversation keeps no trace of the unfinished response.

## Size of results

A single command can print more than the agent can read. expecto limits each result to a percentage of the context window, which is the amount of text that the model can process at once. It keeps the beginning, where the first error usually is, and the end, which shows the outcome, and tells the agent what is missing. The limit also applies to the results of MCP tools and to skills from MCP servers, but not to the user's own skills.
