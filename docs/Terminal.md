# Terminal input and output

This document describes what expecto does with the bytes that pass between the user's terminal and the child: which keys it takes for itself, what it records for the agent, and how it draws its own text. [Design.md](Design.md) introduces the terms.

## Keys

What happens to a key depends on the state ([Design.md](Design.md#states)):

| state | keys that expecto acts on | all other keys |
|:--|:--|:--|
| passthrough | the hotkey | go to the child |
| query | keys that edit, submit, or cancel the query | are dropped |
| executing | Ctrl-C, and answers to a confirmation | are dropped |

**Encoded keys.** A terminal normally sends Ctrl with a character as a single control byte. Programs such as vim and fish can ask the terminal to send an escape sequence instead, that is, several bytes that begin with the byte of Esc. This form distinguishes more keys. expecto has to recognize its keys in this form too, or the hotkey would stop working inside those programs. In passthrough, it interprets only the hotkey this way. Every other key reaches the child exactly as the child asked for it.

expecto recognizes an encoded key only if it arrives in one read. Waiting for more bytes would delay a plain Esc, because Esc is also the first byte of every escape sequence and editors need Esc immediately.

## Replies from the terminal

Not everything that arrives from the user's terminal is a key. A child can ask the terminal a question, such as where the cursor is, and the reply arrives like typed input. fish asks at every prompt and processes no input until it has the reply.

expecto must therefore let replies through to the child even while it withholds the user's keys. Otherwise the shell would never run the command that the agent typed. expecto distinguishes replies from keys by their format: replies are escape sequences that keyboards do not send. There is one ambiguity: some terminals send F3 in the same form as a reply about the cursor position, so F3 can reach the child.

## Query line

expecto draws the query line at the cursor, normally after the shell's prompt, and the user edits it there. The child does not know about it.

A key such as Up, which arrives as an escape sequence and has no function in the query line, is dropped as a whole. If expecto handled the sequence byte by byte, the first byte would act as Esc and cancel the query, and the remaining bytes would reach the child. Alt with a character is an exception that expecto does not handle: it cancels the query, and the character reaches the child.

A line break in pasted text submits the query at that point, and the rest of the text is dropped.

When the user submits the query, expecto does not start a new line. Whether to send Enter to the shell at this point is a decision of the execution ([Execution.md](Execution.md#enter-before-and-after-an-execution)).

## Slash commands

A line that begins with `/` is a command to expecto itself. `README.md` lists the commands. The design follows these rules:

- **Only the first character decides.** The user can see from the color who will receive the line. A query that begins with a path needs a leading space.
- **An unknown command is an error.** expecto does not pass it to the agent, so a typing mistake costs no request.
- **A slash command can be interrupted.** It may have to wait for the LLM, so expecto runs it in the same way as an execution: the child receives no keys from the user, and Ctrl-C stops the command.
- **The agent and the judge learn nothing of it.** The agent cannot use slash commands either, because the keys it types go only to the child.
- **Changes last for the session.** `/model` and `/effort` do not modify the configuration file. `/model` also changes the model of the judge unless the configuration names one for it.

`/dump` saves a conversation to a file for debugging ([Conversation.md](Conversation.md#records-of-the-conversations)). Only the user can read the file. expecto never overwrites an existing file, since a mistyped path could destroy one.

## Captured screen

The agent needs text, but the output of a child is a stream of characters and control sequences that move the cursor, overwrite text, and set colors. expecto feeds a copy of this stream to a terminal emulator in memory and reads the resulting text from it, including the lines that have scrolled off the top.

The emulator does not understand every control sequence and would record parts of the unknown ones as text. expecto removes those sequences before passing the stream to the emulator. expecto matches them by the general format of control sequences rather than a fixed list, so unknown future sequences are removed too.

**New output.** After a command, the agent should get only what the command added. expecto marks the state of the captured screen before it types, and later extracts the text that has been added or changed since:

```
before the command     after the command      new output
$ cd /etc              $ cd /etc
$                      $ ls ssh               $ ls ssh
                       ssh_config             ssh_config
                       $                      $
```

## Drawing on the user's terminal

expecto and the child draw on the same screen, and neither sees what the other draws. The following rules keep the display readable.

**Only one draws at a time.** While expecto shows a spinner, a confirmation, or an answer, it does not read the child's output. The output waits in the buffer of the pty, and the child pauses if that buffer is full. expecto does not read the output into a buffer of its own instead, because that buffer would need a size limit and a rule for what to do when it is full.

**expecto erases little.** The spinner occupies one cell and erases only that cell. An answer needs more room, and so does the confirmation of a command, so expecto clears the screen below the cursor before drawing either. expecto never erases an answer, even an interrupted one, because the text may have scrolled and its position is then unknown.

**The query line is an exception to both rules.** The output of the child continues while the user types a query, and can overwrite the line. When the user cancels the query or changes the middle of it, expecto clears the screen from the query line down.

**expecto's text is recognizable.** Its messages start on a line of their own with a symbol: `»` for what the agent is about to do, `●` for a notice or a result, `▲` for what the user should consider before approving, and `!` for a warning or an error. In a line about a risk, only the symbol and the risk level have a color, and the color of the level depends on the level. The agent's answer has no symbol but stands between two horizontal lines. Commands that the agent types appear in the color of expecto's own text, but only on the user's terminal; the child does not know about the color. The default colors are those of the terminal's theme, so they fit light and dark backgrounds.

**Answers are formatted while they arrive.** LLMs tend to write Markdown. expecto renders bold text, code, and headings, and shows everything else as it is. expecto holds back an opening mark until the closing mark arrives or the line ends, because `**` can also appear in a file pattern such as `src/**/*.py`.
