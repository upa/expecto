# The execution loop

## 1. Loop

The LLM calls a tool, expecto runs it and returns the result, and the loop repeats until a response contains no tool call. That response is the final answer. It is plain text so expecto can stream it.

The loop has no step limit: long tasks are normal, a step count is a poor sign of a runaway, and the user watches with Ctrl-C at hand.

expecto uses the Chat Completions API because compatible backends support the Responses API poorly. It requests one tool call per response so the LLM reviews each result before acting. expecto returns LLM mistakes, such as invalid arguments or an unknown tool or key, as error results and never aborts the loop.

## 2. Terminal tools

- `run_command` types a command and Enter, then returns the new output.
- `send_keys` types raw keys for interactive prompts, full-screen programs, and interrupts, then returns the visible screen and cursor position because position matters more than new output in such programs.

See `Skills.md` for `load_skill` and `MCP.md` for MCP tools.

`send_keys` takes special keys as `<CR>`, `<Esc>`, or `<C-c>`, and a literal `<` as `<lt>`. expecto types a line break in the text as Enter because a bare LF is Ctrl-J, which programs bind differently: emacs indents, nano justifies. It types backslash escapes literally so `printf 'a\n'` arrives intact. An unescaped `<` almost always produces an error, which the LLM can correct.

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

## 9. Planned: safeguard for `run_command`

This section describes a design that is not implemented yet. It will replace the gate in §6, the behavior of `run_command` in §2, and the handling of Ctrl-C in §7. `send_keys` and MCP tools stay outside the gate.

### 9.1 Principles

- The LLM that operates the terminal (the worker) does not judge risk. Terminal output can manipulate it, and it is biased toward its own plan.
- A second LLM conversation (the judge) classifies the commands without seeing terminal output or the worker's words. Deterministic checks set a floor under its answer, and the stricter of the two applies.
- The user gets the information and the time to stop a command before it runs. expecto sends nothing to the child process until then.

```
 user query
     |
     v
 +--------+  run_command(commands)   +--------+  reject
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
     |  output + execution record        v
     +------------------------------ type the commands one by one
```

### 9.2 Risk levels

From least to most strict:

| level | meaning |
|:--|:--|
| `readonly` | changes nothing |
| `mutating` | changes state or interrupts a service briefly, but is recoverable and limited in scope: `systemctl restart`, `clear bgp`, candidate config edits |
| `unknown` | origin, behavior, or target cannot be determined: `curl ... \| sh`, a script whose content the judge has not seen |
| `destructive` | cannot be undone, has a wide impact, or goes against or beyond the user's goal: deleting data, reloading a device, committing a network configuration |

The examples only illustrate the levels. The judge decides from the context, and the same command can get a different level in another situation.

`readonly` commands run at once without a message. Commands at any other level need `y` if the level is at or above `confirm_level`. Otherwise they run after `confirm_delay_ms` unless the user stops them.

With `confirm_level = "never"`, expecto does not call the judge and ignores the dangerous patterns. Every command, including a read-only one, is shown and runs after `confirm_delay_ms`, and nothing needs `y`.

### 9.3 Tool schema

The worker passes only the commands.

```json
{
  "type": "function",
  "function": {
    "name": "run_command",
    "description": "Execute commands in the user's terminal, one by one in order. Each is typed followed by Enter, and the next one is typed after the output settles. Returns the new terminal output and how far the commands ran. The remaining commands are not typed if a command appears to fail or to wait for input. The commands are reviewed as a whole before any of them runs, and the user may decline them.",
    "strict": true,
    "parameters": {
      "type": "object",
      "properties": {
        "commands": {
          "type": "array",
          "items": {"type": "string"},
          "description": "The commands, in the syntax of the target system. Group commands that form one change. Put a command that moves to another target, such as ssh, last. Put a command that makes a change permanent (such as commit) in a separate call, after the result of the change can be reviewed. In a shell, join commands that depend on each other with &&. Control characters other than line feeds are rejected."
        }
      },
      "required": ["commands"],
      "additionalProperties": false
    }
  }
}
```

Grouping lets the judge and the user see a whole change at once: `set ...` alone does not show whether it will be committed. `commit` is separate so the user approves it with the actual diff on the screen.

### 9.4 Checks

| result | condition |
|:--|:--|
| error result | an empty list, or a control character (C0, DEL, C1) other than a line feed: a tab, for example, triggers completion, so a command other than the reviewed one would run |
| `destructive` | a match with a dangerous pattern (§6) |

### 9.5 What the worker receives

The worker keeps the conversation described in `Conversation.md`. Only the tool schema and the tool results change.

```
 Chat Completions request (worker)
 +-----------------------------------------------------------------+
 | model, stream, parallel_tool_calls=false                        |
 | tools     run_command, send_keys, [load_skill], [mcp__*]        |
 | messages                                                        |
 |   system     base prompt, skills, MCP note, AGENTS.md           |
 |   user       screen + goal 1                                    |
 |   assistant  run_command {"commands": ["configure", ...]}       |
 |   tool       terminal output + execution record                 |
 |   assistant  run_command {"commands": ["commit"]}               |
 |   tool       terminal output + execution record                 |
 |   assistant  final answer                                       |
 |   user       new output + goal 2                                |
 +-----------------------------------------------------------------+
```

The judge's risk and reason never enter this conversation. When the user declines, the worker learns only that.

### 9.6 What the judge receives

The judge uses the same backend and client but a history of its own. It has no tools and answers using a fixed JSON schema.

```
 Chat Completions request (judge)
 +-----------------------------------------------------------------+
 | model=judge_model                                               |
 | response_format   risk, reason (JSON schema, strict)            |
 | messages                                                        |
 |   system     review instructions                                |
 |   user       review 1: events, terminal line, commands          |
 |   user       review 2: events, terminal line, commands          |
 |   user       review 3: events, terminal line, commands          |
 |                                          ^ judged now           |
 +-----------------------------------------------------------------+
```

Each review appends exactly one user message: the events since the previous review in order, the line the cursor is on, and the commands to judge.

```
## Events
commands: stopped after 2 of 4, error message detected
send_keys: "<C-c>"
goal: "commit it"

## Terminal Line (untrusted)
"user@router# "

## Commands to Review
["commit"]
```

The message stays in the history even if the judge fails, times out, or is interrupted, so the next review can refer to it.

| event | content |
|:--|:--|
| `goal` | the user's query |
| `commands` | how far the commands of the previous review ran: all typed, stopped after N of M with a fixed reason, declined by the user, or interrupted by the user after N of M (0 if none ran) |
| `send_keys` | the keys |
| an MCP tool's name | the arguments, cut to a short length |

expecto writes the `commands` event from its own knowledge and never quotes the terminal in it. "All typed" does not mean success, because expecto sees no exit status. Everything else is JSON-encoded so that text inside it cannot imitate an event or a section.

The judge does not receive the worker's text, terminal output other than that one line (cut to a short length), MCP results, `load_skill` calls, the user's `AGENTS.md`, or its own earlier answers. Without those answers, one approval does not become a precedent.

The answer follows this schema. `reason` is one sentence for the user in the language of the goal: what changes and what could go wrong. It is empty for `readonly`.

```json
{
  "type": "json_schema",
  "json_schema": {
    "name": "command_review",
    "strict": true,
    "schema": {
      "type": "object",
      "properties": {
        "risk": {
          "type": "string",
          "enum": ["readonly", "mutating", "unknown", "destructive"]
        },
        "reason": {"type": "string"}
      },
      "required": ["risk", "reason"],
      "additionalProperties": false
    }
  }
}
```

The review instructions contain the levels in §9.2 and these rules:

- Give the whole list one level, that of its most dangerous command.
- When in doubt, choose the stricter level.
- Use the goals only to raise the level. An explicit request never lowers it.
- Assume that any command may fail while the ones after it still run, and raise the level if that could do harm. For example, if `ssh router` fails, the commands after it run on the local host.
- Changing expecto's own configuration or stored approvals is `destructive`.
- Do not assume that commands in earlier calls succeeded.

### 9.7 Prompt cache

A cache hit needs an identical prefix. The prefix starts with the tool definitions or the answer schema, followed by the system prompt and the messages.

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

### 9.8 Confirmation

expecto draws the commands while the judge works, then adds the reason and the keys. When the review or the user has decided, it erases the drawing, and if the commands are to run, it types the real ones. Nothing is typed before approval, because a declined command left on the line would run with the newline that ends the execution (§3).

The drawing starts at the prompt, so the typed commands take its place. The first `run_command` of an execution has no fresh prompt yet, so its drawing starts below the query text, and expecto sends the prompt nudge (§3) just before typing.

```
router# configure
        set interfaces et-0/0/0 unit 0 family inet address 1.1.1.1/32
        show | compare
        commit check
[mutating: adds an address to the candidate config; not active until commit]
[Enter: run  n: decline  Ctrl-C: stop  runs in 5s]
```

| key | during the delay | when `y` is needed |
|:--|:--|:--|
| Enter | run now | ignored |
| `y` | run now | run this time |
| `s` / `a` | pause the countdown | allow for the session / permanently, if offered (§9.10) |
| `n` | decline | decline |
| Ctrl-C | end the execution | end the execution |
| other, including Esc | pause the countdown | ignored |

- While the judge works, only Ctrl-C has an effect. After that, expecto ignores all other keys for the first 0.3 seconds so that key repeat does not approve the commands.
- A paused countdown does not resume. The commands wait until the user runs or declines them.
- After a decline, the worker continues. The third decline in a row ends the execution.
- If the commands do not fit on the screen, the drawing scrolls and cannot be erased, so it stays. Such commands need `y` unless they are `readonly`.
- When a dangerous pattern sets the level, expecto also shows the pattern.
- expecto removes control characters from the reason before showing it.
- If the judge fails or exceeds `judge_timeout_ms`, expecto says so and requires `y`.

### 9.9 Running the commands

expecto types the commands one at a time and waits for the output to settle in between. It types a line break inside a command, such as a here-document, as Enter without waiting.

It drops the remaining commands, along with their approval, when:

- the output of a command matches a built-in list of common error messages and input prompts
- the output does not settle within `threshold_ms`
- the user presses Ctrl-C

The list need not be complete. A miss only means that the next command is typed, and a false match only returns control to the worker early.

Ctrl-C also goes to the child process if the execution has run `run_command` or `send_keys`. A silent command looks finished, so expecto cannot tell whether one is still running, and Ctrl-C at an idle shell prompt is harmless.

### 9.10 Stored approvals

`s` and `a` are offered only for a single one-line command that needs `y` because its final level, the stricter of the level set by the checks and the judge's answer, is `unknown`. They are not offered when the judge fails. `s` lasts for the session. `a` is stored in `allowed_commands.txt` in the configuration directory (`Config.md`) with mode 0600. It is the only file expecto writes there. expecto reads it only at startup, so the worker cannot approve its own commands within a session.

An approval matches the exact text. As long as the final level is still `unknown`, the command then runs after `confirm_delay_ms` instead of needing `y`. The delay remains because the same text can do something else later: a script may have changed, a download may differ, or the terminal may be on another host.

### 9.11 Settings

| key | default | meaning |
|:--|:--|:--|
| `confirm_level` | `unknown` | lowest level that needs `y`: `mutating`, `unknown`, or `destructive`; `never` turns off the judge and the `y` confirmation (§9.2) |
| `confirm_delay_ms` | 5000 | delay before commands other than `readonly` below that level run |
| `judge_model` | same as `model` | model of the judge |
| `judge_timeout_ms` | 10000 | limit for one review |

### 9.12 Limitations

- A dangerous command that the judge calls `readonly` and the checks miss runs at once.
- The judge does not see what the worker read, such as a script's content or signs of a production host, so it asks for `y` more often.
- The judge does not see what the user typed by hand. The terminal line is the only hint about the target.
- The delay protects only a user who is watching.
- Every `run_command` call costs one more request and its latency.

### 9.13 Open point

The judge's history has only user messages after the system prompt (§9.6). The chat templates of some local models require user and assistant messages to alternate, so a backend that serves such a model may reject the request.

### 9.14 Order of work

1. Send Ctrl-C to the child process, and remove Esc from the keys of the current y/n prompt, where an arrow key also counts as Esc because its sequence begins with ESC.
2. Add the judge and only log its answers, to measure its latency and compare them with the worker's classification (§6).
3. Add the four levels, the checks, and the confirmation, and remove the worker's classification.
4. Accept several commands per call and stop midway.
5. Store approvals.
