# Safeguard

The safeguard stands between the agent and the terminal. Before expecto types a command or keys for the agent, the judge, an LLM in a separate conversation, rates the risk, and the user confirms what is risky. This document describes the rating, the confirmation, and what they cannot prevent. [Design.md](Design.md) introduces the terms.

## Principles

- **The agent does not rate its own commands.** The agent is biased toward its own plan, and text on the terminal, such as a log or a web page, can mislead it.
- **The judge sees as little untrusted text as possible.** What cannot reach the judge cannot mislead it.
- **An LLM is not the only check.** Fixed patterns catch the most destructive commands, whatever the judge says.
- **Nothing is typed before the decision.** A command that was typed first and then declined would stay on the command line and combine with whatever is typed next.

```
 command or keys from the agent
            |
            v
   +-----------------+  not typeable
   |  fixed checks   |----------------> error message to the agent
   +-----------------+
            |
            v
   +-----------------+
   |      judge      |  risk level and reason
   +-----------------+
            |
            v
   +-----------------+  declined
   |  confirmation   |----------------> "declined" to the agent
   | (unless it only |
   |     reads)      |
   +-----------------+
            |
            v
     typed into the pty
```

Tools that type nothing into the terminal do not take this path. `wait` and the user's own skills need no check. MCP tools act outside the terminal, and the user has chosen to configure their server, so expecto only shows the name of each tool that the agent calls. Skills from MCP servers have a confirmation of their own ([Extensions.md](Extensions.md#skills-from-mcp-servers)).

## Risk levels

| level | meaning | what happens |
|:--|:--|:--|
| `readonly` | changes nothing | typed at once, without a confirmation |
| `mutating` | changes something, but the change is limited and can be undone | shown, and typed after a delay unless the user stops it |
| `unknown` | the judge cannot tell what it does or where | shown, and typed only if the user approves |
| `destructive` | cannot be undone, has wide impact, or goes beyond what the user asked for | shown, and typed only if the user approves |

`confirm_level` sets the lowest risk level that requires approval; the table shows the default, `unknown`. The delay exists because asking for every small change would teach the user to approve without reading.

With `confirm_level = "never"`, there is no rating and no pattern check. Every command is shown and typed after the delay, even one that does not fit on the screen, and keys are typed at once.

## Fixed checks

expecto rejects a command that contains control characters other than line breaks. A tab, for example, would trigger shell completion, so the command that runs would differ from the command that was rated.

A command or keys that match a dangerous pattern are always `destructive`. The built-in patterns cover only unmistakable cases such as `rm -rf /`, because no list can cover every shell and device. Users can add their own patterns.

## Judge

The judge uses a separate LLM conversation, by default with the same model as the agent. For each command, it receives one message with three parts:

- **What has happened since the last rating**: the user's queries, whether the previous command was typed, declined, or interrupted, keys typed without a rating, calls to MCP servers, and skills loaded from MCP servers.
- **The line of the cursor**, usually the prompt. It hints at the host and at the mode, for example whether a router accepts configuration changes.
- **The command or the keys.**

The judge answers with a risk level and one sentence for the user explaining what could go wrong.

What the judge does not receive matters just as much:

- **The words of the agent**, because they would argue for the command.
- **The rest of the terminal**, because a program or a file may contain text that calls something harmless.
- **Its own earlier ratings**, because one low rating could become a precedent for the next.

The earlier messages remain in the conversation, so the judge knows which commands have led to this one.

The instructions to the judge follow one rule: context may raise the level but never lower it. A user's explicit request, a comment in the command, or reassuring text on the screen does not make a command safer. When in doubt, the stricter level applies.

If the judge fails or takes too long, the user has to approve the command.

## Commands with several lines

A command may have several lines, for example a here-document or the configuration lines of one change on a network device. They are rated and confirmed together. expecto types all lines without checking the output in between, so the judge must assume that any line may fail while later lines still run.

Many network devices collect changes first and apply them only on `commit`. The agent is told to send a command like `commit` in a separate call, so that the user can see the pending changes on the screen when approving it.

## Keys

What a key does depends on the program that receives it. `y` can restart a router, and in vim the keys `:!rm -rf /` run a shell command. The judge therefore rates keys together with what is already there: the line that they complete, or the edit that they save.

- Keys that only move the cursor or scroll are typed without a rating.
- An approval of keys is never stored, because the same keys do something else on another screen.
- The agent is told to send all keys together in one call until it needs to see the screen, because each rating takes time.

## Confirmation

```
router#
┌──────────────────────────────────────────────┐
│ » set interfaces et-0/0/0 description uplink │
└──────────────────────────────────────────────┘
▲ Risk: mutating - changes the candidate config; not active until commit

Approve? [Y/n/space] (space: pause). Runs in  8s y
        set interfaces et-0/0/0 description uplink
```

The confirmation appears below the current line and remains there as a record of what was asked and answered. The box contains exactly what will be typed: `»` begins each line of the command, and a row without it continues the row above. An approved command is typed below it. For the first command of an execution, the shell shows a new prompt there ([Execution.md](Execution.md#enter-before-and-after-an-execution)). For later ones, expecto only moves the cursor of the user's terminal, because Enter might answer a question that the child is asking. Such a command appears without a prompt in front, as in the example. The cursor keeps its column, because a shell such as fish redraws its command line relative to it.

These rules guard against approving something by accident:

- During the delay, any key without another meaning pauses the countdown permanently. A user who hits a key in a hurry wants the command not to run.
- Right after the confirmation appears, keys are ignored for a moment, so a key that is still held down does not answer the confirmation.
- A `y` inside pasted text does not count as an answer.
- A command that does not fit on the screen needs an approval, because the user cannot see all of it.
- Invisible characters in a command are spelled out.

When the user declines, the agent learns only that the user declined, and may try something else. The execution ends after three declines in a row. Declined skills count too. The count starts over when a command or rated keys are typed, even if they needed no approval.

## Stored approvals

If a one-line command needs an approval because its level is `unknown`, the user can allow it for the session or permanently. From then on, when the judge rates the same text `unknown` again, it is typed after the delay instead of waiting for an approval. A stricter rating still needs one. The delay stays because the same text can do something else later: a script may have changed, or the terminal may be on another host.

Permanent approvals are stored in a file ([Config.md](Config.md#files)). expecto reads it only at startup, so a command of the agent that writes to it approves nothing in the same session.

## Limitations

- A dangerous command that the judge rates `readonly` and no pattern matches is typed at once.
- The delay helps only a user who is watching.
- The judge does not know what the agent has read, such as the content of a script, or what the user has typed by hand. It therefore rates some commands too strictly, and the user has to approve more often than necessary. For keys, it may be wrong about the program that receives them.
- A dangerous pattern does not match keys that are spread over several calls.
- If a line of a multi-line command asks for input, the next line becomes the answer.
- fish keeps a line with a syntax error on its command line. The next command is appended to that line, so what runs is not what was rated.
- Every rating costs a request and its waiting time.
- In the API, each message has a role, such as `user` or `assistant`. The conversation with the judge has no `assistant` messages, because the judge does not see its earlier ratings. Some local models accept only conversations in which the two roles alternate. With such a model, the requests for a rating may fail, and the user then has to approve every command.
