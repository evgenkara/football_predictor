# Stateful Codex Workflow

This directory defines a lightweight, repository-level workflow for resuming long Codex tasks from concise, durable state. It is inspired by long-horizon agent state patterns, including `SKILL.state`, but it does not claim that the Codex runtime natively implements `SKILL.state`.

Tracked files:

- `state.schema.json` defines the runtime state format.
- `state.example.json` shows a representative state record.
- `templates/task.md` defines the task brief format.

Local runtime files are Git-ignored:

- `state.json` records completed work, current context, validation results, unresolved issues, and the next action.
- `task.md` contains the active task brief.
- `decisions.md` contains only durable architectural decisions.

When `state.json` exists, follow the protocol in the repository `AGENTS.md`. Keep state compact and update it after each meaningful phase; do not store terminal transcripts or reconstruct work already recorded as complete.
