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

The directory name identifies the skill; a different `name` in the frontmatter only causes a warning. expecto warns and skips any directory without a usable `SKILL.md`.

expecto parses only flat `key: value` frontmatter to avoid a YAML dependency and ignores unknown keys. Each skill must define `description` because the LLM selects a skill by it alone; `description` should say what the skill covers and when to use it.

expecto reads every `SKILL.md` at startup, so editing one requires a restart. `/skills` lists the skills read at startup, which are the ones the LLM can load. expecto reads bundled files when the LLM asks for them, so edits take effect at once.

## 2. `load_skill`

expecto offers `load_skill` only when skills exist. It takes `name` and `file`, where an empty `file` loads the skill's own instructions. The instructions end with a list of the bundled files so a procedure can refer to its own checklist or script.

expecto reads skill files itself instead of having the LLM use `run_command`, because they live on the machine running expecto while the terminal may be on another host. For the same reason, expecto never tells the LLM the local path. `file` must stay inside the skill directory even after resolving symbolic links, because `load_skill` is not a general file reader.

expecto shows each load as `▸ skill: <name>`. Errors list the available skills or files so the LLM can correct itself. expecto does not cap result size.
