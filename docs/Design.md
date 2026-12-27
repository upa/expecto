# expecto design

Read this document first. It explains what expecto is for, the parts it is made of, and what happens between a user's request and the answer. The other documents describe one part each and use the terms defined here.

## Purpose

expecto lets an LLM operate the terminal that the user is working in. The user starts `expecto`, gets their usual shell, and works as before. When they press a hotkey (by default Ctrl-/) and type a request, such as "find out why nginx does not start", an LLM types commands into the same terminal until the request is fulfilled. The user watches every step and can stop the LLM with Ctrl-C.

expecto wraps the terminal, not a shell. It sits between the user's terminal and the program running in it, so it also works on a remote host reached over `ssh` and on the command line of a router or a switch. No software has to be installed on the remote host or device.

The drawback is that expecto cannot rely on any particular shell. Some shells report useful events, such as when a command has finished. expecto uses those reports when available, but must also work without them.

Non-goals: Windows, a graphical or full-screen interface, the features of a terminal multiplexer, password management, and audit logging.

## Terms

| term | meaning |
|:--|:--|
| user's terminal | the terminal emulator in which the user started expecto |
| child | the program that expecto runs: the user's shell, or another command such as `ssh myrouter` |
| pty | pseudo-terminal: the pair of devices through which expecto is the terminal of the child |
| session | the time from the start of expecto to its end |
| query | one request that the user types after pressing the hotkey, in the *query line* that expecto draws at the cursor |
| agent | the LLM that fulfills queries by operating the terminal |
| judge | a second, separate LLM conversation that rates the risk of what the agent wants to type |
| rating | the answer of the judge for one command or one sequence of keys: a risk level and a reason |
| confirmation | the question by which the user approves or declines what the agent wants to type |
| tool | an action that the agent can request, such as "run this command" |
| execution | the work on one query, from Enter until the agent has answered or the work is stopped |
| captured screen | the screen that expecto keeps in memory and shows to the agent (see [Two screens](#two-screens)) |

## Architecture

```
 user's terminal                     expecto                              child
+----------+  keys   +-----------------------------------+  keys   +-----------------+
| keyboard |-------->|              relay                |-------->| shell, ssh,     |
| screen   |<--------|                                   |<--------| editor, ...     |
+----------+ output  +-----------------------------------+ output  +-----------------+
     ^                    | query         | copy of output     ^
     |                    v               v                    |
     |               +-----------+   +----------+              |
     |               | execution |<--| captured |              |
     +---------------|   loop    |   |  screen  |              |
      expecto's own  +-----------+   +----------+              |
      messages         ^       |                               |
                       |       | command or keys               |
                       v       v                               |
                    +-----+  +-----------+  approved           |
                    |agent|  | safeguard |---------------------+
                    |(LLM)|  +-----------+
                    +-----+    ^
                               v
                             +-------------+
                             | judge (LLM) |
                             +-------------+
```

| part | responsibility | document |
|:--|:--|:--|
| relay | passes keys to the child and output to the user; recognizes the hotkey and reads the query | [Terminal.md](Terminal.md) |
| captured screen | turns the child's output into text for the agent | [Terminal.md](Terminal.md) |
| execution loop | sends the conversation to the agent, carries out the tools it calls, and notices when a command has finished | [Execution.md](Execution.md) |
| safeguard | has the judge rate each command, and asks the user to confirm risky ones | [Safeguard.md](Safeguard.md) |
| conversation | keeps what the agent and the judge have been told, and shortens it when it grows too long | [Conversation.md](Conversation.md) |
| extensions | tools from MCP servers (external programs that offer tools to an LLM), and skills (written procedures that the agent loads when it needs them) | [Extensions.md](Extensions.md) |
| configuration | files, precedence, and the handling of mistakes in them | [Config.md](Config.md) |

[Development.md](Development.md) maps these parts to the modules of the source code.

### Two screens

The child's output goes to two places: the user's terminal, and, as a copy, the captured screen, which is a terminal emulator in memory.

expecto draws the query line, confirmations, and answers only on the user's terminal. Neither the child nor the captured screen knows about them. The agent therefore never reads expecto's own messages as if they were terminal output. The drawback is that the two screens differ, and expecto has to keep its own text from colliding with the child's output.

### One query from start to end

1. The user presses the hotkey. expecto stops passing keys to the child and draws a query line at the cursor ([Terminal.md](Terminal.md#query-line)).
2. The user types the query and presses Enter. An execution begins.
3. expecto sends the agent the query together with the terminal text that the agent has not seen yet ([Conversation.md](Conversation.md#what-a-query-carries)).
4. The agent answers with a tool call, for example the command `systemctl status nginx`.
5. The safeguard has the judge rate the command. A command that only reads something goes ahead. expecto shows any other command with its risk. If the risk is limited, the command goes ahead after a delay unless the user stops it. Otherwise, it goes ahead only if the user approves it ([Safeguard.md](Safeguard.md)).
6. expecto types the command into the pty, as the user would. The shell runs it, and the output appears on the user's terminal.
7. expecto waits until the command has finished or needs input ([Execution.md](Execution.md#completion-detection)), and returns the new output to the agent.
8. Steps 4 to 7 repeat until the agent answers without calling a tool. expecto shows this final answer and passes keys to the child again.

The conversation continues with the next query, so the agent remembers what it did before.

## States

```
[passthrough] --(hotkey)--> [query] --(Enter)--> [executing]
      ^                        |                      |
      +-----(Esc / Ctrl-C)-----+                      |
      +---------(the execution ends)------------------+
```

In passthrough, expecto only relays and records. In the other two states, the child receives no keys from the user: the query is not meant for the child, and a key press during an execution would mix with what the agent types.

A line that begins with `/` is not a query but a command to expecto itself, such as `/model`. That command passes through the same states ([Terminal.md](Terminal.md#slash-commands)).

## Concurrency

Everything runs in one thread on one asyncio event loop. The relay consists of callbacks that run whenever the user's terminal or the pty has data. All other work waits without blocking the loop, so expecto notices Ctrl-C at any time, whether it is waiting for the LLM, a command, or a key press. With threads, the relay and the execution would need locks around the screen and the pty.

Besides the main task of the session, these tasks can exist:

- **The execution**, at most one. Ctrl-C cancels it. The cancellation takes effect wherever the task is waiting, and also aborts a request to the LLM.
- **An automatic compaction**, which shortens the conversation in the background after an execution ([Conversation.md](Conversation.md#compaction)). It does not belong to the execution, so Ctrl-C does not stop it.
- **The spinner**, an animated character that shows that expecto is waiting.

Writes to the terminal, the pty, and the log file are synchronous. They are short, but a terminal that stops accepting output also stops expecto.

## Start and end of a session

At the start, expecto reads the configuration, connects to the MCP servers, switches the user's terminal to raw mode, and starts the child. In raw mode, the terminal passes on each key press immediately and leaves its interpretation to expecto. [Extensions.md](Extensions.md#mcp-servers) explains why the connections come first.

When the size of the user's terminal changes, expecto passes the new size on to the child and the captured screen.

The session ends when the pty closes, normally because the child has exited. expecto cancels any running execution, closes the connections to the MCP servers, restores the terminal, and exits with the child's exit status. expecto does not handle SIGTERM, so the terminal stays in raw mode after that signal; `reset` repairs it.

expecto refuses to start inside another expecto session, because the outer session would intercept the hotkey. expecto detects nesting using the environment variable `EXPECTO_ACTIVE`, which it sets for the child. The variable does not cross `ssh`, so a nested session on a remote host goes unnoticed.

## Safety

An LLM can be wrong, and text on the terminal can mislead it. expecto cannot confine what a command does, because the command may run on a remote host. expecto relies on two other measures:

- **Visibility.** Commands appear in the user's own terminal while they are typed, and Ctrl-C stops the agent at any time.
- **Rating and confirmation.** The judge rates commands and keys before they are typed, and the user confirms risky ones. These two steps lower the risk but guarantee nothing. [Safeguard.md](Safeguard.md#limitations) lists the weak points.

Secrets are not protected:

- expecto sends nothing to the LLM until the user submits a query. The query and the results during its execution then carry the text of the terminal, including any password, key, or token in it. Masking them could never be complete: line wrapping splits long tokens, and an encoded secret matches no known pattern. A password typed at a prompt that hides its input stays off the screen and does not reach the LLM.
- Two logs, both off by default, contain secrets too. The request log contains the text that is sent to the LLM. The raw log for debugging contains every key that the user presses, including passwords.
- The user cannot answer a password prompt during an execution, because the child receives no keys from the user. expecto does not recognize password prompts. It could do so for a local program, which turns off the echo of its pty, but not for a program on the far side of `ssh`.

## Limitations

Limitations of a single part are listed in its document. These concern the whole:

- expecto draws over a full-screen program such as `vim` and does not restore what it covers. Ctrl-L makes most of these programs redraw their screen.
- There is no limit on the tokens or the cost of an execution.
- The key presses of input methods, for example for Japanese, have not been tested systematically.

## TODO

- Safety: mask secrets, let the user answer a password prompt, offer a read-only session.
- Execution: limit tokens or cost, detect the end of a command by the marks that some shells print around it (known as OSC 133), improve the instructions to the agent.
- Conversation: compact by shortening only old tool results.
- MCP: reconnect a server that dies, pass its stderr through the relay, support resources and prompts, select tools per server.
- Skills: limit the size of the user's skills, support skills of a project.
- Command-line flags for the hotkey and for the length of silence that ends a wait.
- Record sessions or screenshots for verification.
- Several sessions at the same time.
