# Extensions

The agent can operate the terminal without any setup. Users can extend it in two ways. **MCP servers** give it tools beyond the terminal, such as access to an issue tracker. MCP, the Model Context Protocol, is a standard by which programs offer tools to an LLM. **Skills** give it knowledge: written procedures for particular kinds of tasks. `README.md` explains how to set them up. This document describes how they fit into the design. [Design.md](Design.md) introduces the terms.

## MCP servers

expecto connects to all configured servers before it starts the child. Their tools are part of every request to the agent, and that part must not change during the session ([Conversation.md](Conversation.md#prompt-cache)). Warnings are also easier to read before the child draws anything. The drawback is that slow servers delay the start of the shell. expecto connects to them one after another and waits at most `connect_timeout_ms` for each.

- **A failing server does not stop expecto.** expecto skips the server with a warning. A side service must not keep the user from getting a shell. Because the warning soon scrolls away, `/mcps` shows the reason again.
- **Servers do not get the API key.** A server that expecto starts as a program receives a minimal environment and the variables configured for it, not the environment of expecto, which contains the key.
- **Names show the origin.** A tool is called `mcp__<server>__<tool>`, so servers can offer tools of the same name.
- **The server checks the arguments of a call.** For its own tools, expecto has the LLM backend enforce the format of the arguments. The backend can do so only for a restricted kind of format, which most MCP tools do not follow.

The result of a tool goes to the agent as text. A tool that fails returns an error message, which the agent can react to.

**Limitations:** A server that dies is not reconnected. The diagnostic output of a server that runs as a program goes straight to the user's terminal and can disturb the display. A tool call has no time limit of its own in expecto, but Ctrl-C ends the wait.

## Skills

The user's `AGENTS.md` is part of every request, so it should be short. A skill can be long, because the agent reads it only when it is needed. The instructions to the agent contain only the name and the description of each skill. When a query matches a description, the agent loads the text with the tool `load_skill`. A skill can include additional files, such as a checklist, which the agent loads in the same way.

expecto reads skill files directly. The agent cannot read them with a command, because the terminal may be on another host. `load_skill` can read only files inside the skill directory, so it does not give the agent access to other files.

Skills are read once, at startup, for the same reason that tools are fixed. Only the content of additional files is read when the agent asks for it.

## Skills from MCP servers

An MCP server can offer skills too, through an [extension of the protocol](https://github.com/modelcontextprotocol/ext-skills). They differ from the user's own skills in one respect: someone else wrote them. That text can instruct the agent to run commands, and nothing on the screen would show that a later command came from the skill.

- **The user decides.** Before the agent receives such a skill, expecto asks the user, whatever `confirm_level` is. The user can view the skill first: its main text, and the names and sizes of its other files. The approval covers these files too, even if the user has not viewed the skill. It holds for the session, but only as long as the content stays the same.
- **The content cannot change unnoticed.** The server publishes a digest, a kind of fingerprint, for each file. expecto uses a file only if it matches, so the approval stays tied to one content. A matching digest does not show that the content is harmless. expecto ignores skills without digests.
- **The agent is told about the origin.** Such skills are listed separately, and the text comes with a note that the user's instructions take precedence.
- **An approval covers only the text.** The commands that the agent derives from it are rated like any others ([Safeguard.md](Safeguard.md)).
- **Settings inside the skill have no effect.** The header of a skill can, for example, list tools that may run without asking. expecto removes the header.
