# Skills

`AGENTS.md` applies to every query, so it must stay small. A skill is the opposite: a long procedure that matters only for occasional queries. The system prompt lists only each skill's name and description, and the LLM loads the rest with `load_skill` when the goal matches.

## 1. Layout

```
~/.expecto/skills/
├── bgp-troubleshooting/
│   ├── SKILL.md
│   └── checklist.md        # bundled file
└── junos-upgrade/
    └── SKILL.md
```

The directory name identifies the skill; a different `name` in the frontmatter only causes a warning. expecto warns and skips any directory without a usable `SKILL.md`, and any whose name begins with `mcp:`, which marks the skills of MCP servers (§3).

expecto parses only flat `key: value` frontmatter and ignores unknown keys. Each skill must define `description` because the LLM selects a skill by it alone; `description` should say what the skill covers and when to use it.

expecto reads every `SKILL.md` at startup, so editing one requires a restart. `/skills` lists the skills read at startup, which are the ones the LLM can load. expecto reads bundled files when the LLM asks for them, so edits take effect at once.

## 2. `load_skill`

expecto offers `load_skill` only when the user has skills or an MCP server supports them (§3). It takes `name` and `file`, where an empty `file` loads the skill's own instructions. The instructions end with a list of the bundled files so a procedure can refer to its own checklist or script.

expecto reads skill files itself instead of having the LLM use `run_command`, because they live on the machine running expecto while the terminal may be on another host. For the same reason, expecto never tells the LLM the local path. `file` must stay inside the skill directory even after resolving symbolic links, because `load_skill` is not a general file reader.

expecto shows each load as `▸ skill: <name>`. Errors list the available skills or files so the LLM can correct itself. expecto does not cap the size of the user's own skills.

## 3. Skills from MCP servers

An MCP server can provide skills through the MCP extension `io.modelcontextprotocol/skills` ([specification](https://github.com/modelcontextprotocol/ext-skills)). expecto lists them at startup under a separate heading in the system prompt, which says that someone other than the user wrote them. No file is fetched until it is needed.

### 3.1 Names

A skill is named `mcp:<server>:<skill>`, where `<server>` is the name in `config.toml`. When several skills of a server share a name, the path in each skill's URI replaces `<skill>`, as in `mcp:docs:billing/refunds`. For a skill that the server does not list but mentions elsewhere, `load_skill` also takes `mcp:<server>:<URI>`.

expecto skips a skill whose server publishes no digests for its files, because it could not verify them.

### 3.2 Approval

The text of such a skill can make the LLM run commands, and nothing on the screen ties a later command to it. expecto therefore asks before loading one, whatever `confirm_level` is:

```
▸ skill: mcp:docs:refunds
  Handle a refund. Use when a customer wants to return a book.
! From the MCP server docs. It can make the agent run commands

Load? [y/N/v] (v: view the whole skill)
```

- `v` shows the whole `SKILL.md` and the names and sizes of the other files, then asks again. The text shown is the text that is loaded. Hidden characters are spelled out.
- Enter declines. The LLM then learns only that the user declined, and the third decline in a row ends the execution, as for commands (`Safeguard.md`).
- The approval lasts for the session, but if any file of the skill changes, expecto says so and asks again.
- The approval covers the other files of the skill. expecto shows each one it loads.

The approval does not extend to commands: each one is still reviewed.

### 3.3 Loading

expecto fetches the current list of files and digests before it asks, and checks the size and digest of every file it reads against that list. A file that does not match is not used. If `SKILL.md` changes between the question and the read, expecto asks again. The other files must match the list from when the skill was loaded; when one does not, the LLM is told to load the skill again.

The LLM receives the text with a note that names the server and says that the user's instructions take precedence. The frontmatter is left out, so fields such as `allowed-tools` have no effect. Results are cut to the same size as those of MCP tools (`Execution.md`). expecto keeps no copy on disk.
