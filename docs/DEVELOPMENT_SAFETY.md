# Development Safety Runbook

This repository has two worktrees with different operational roles:

- Production worktree: `/data/projects/football_predictor`
- Codex development worktree: `/data/projects/football_predictor_codex`
- Production branch: `main`
- Development branch: `codex-development`

The production collector and PostgreSQL database contain operational and
historical data. They must never be used as an ordinary development or test
environment. Development commands must be run from the Codex worktree and must
use explicit isolated settings where applicable.

## Safe commands

Run the deterministic safe suite from any directory with:

```bash
/data/projects/football_predictor_codex/scripts/run_safe_tests.sh
```

From the Codex repository root, the equivalent command is:

```bash
scripts/run_safe_tests.sh
```

The runner selects only `tests.safe`, explicitly uses
`config.settings_test`, and configures an in-memory SQLite database. It does
not select legacy tests, invoke collectors, or use PostgreSQL.

These read-only checks are also safe from the Codex worktree:

```bash
git status --short
git diff --check
git diff --stat
```

Files named `test_*.py` elsewhere in the existing project are **not
automatically safe tests**. Several are diagnostic scripts or provider tests.
Do not run them without first inspecting their complete contents and receiving
any authorization needed for database or network access. In particular, never
substitute an unscoped `python manage.py test` for the safe runner.

## High-risk commands and operations

The following require deliberate review and explicit authorization. Never run
them as routine development validation:

- `python manage.py migrate` or `python manage.py makemigrations`
- collector, historical collection, or backfill management commands
- `scripts/sync_restore.sh` or `scripts/sync_push.sh`
- global synchronization commands between worktrees or environments
- live SofaScore, API-Football, OddsPapi, or Telegram tests
- database restore, recreation, dropping, truncation, or bulk deletion
- commands that point Django at production settings or PostgreSQL
- destructive Git commands, including `git reset --hard`, `git clean -fd`,
  force pushes, destructive checkouts, and history rewriting

Before any authorized high-risk operation, verify the current worktree,
branch, settings module, database target, command scope, and rollback plan.
Collector and provider commands also require review of quota, pacing, cursor,
batch-size, and timezone effects.

## Test-setting boundaries

`config.settings_test` is test-only. It provides harmless import placeholders,
sets `DEBUG` to false, uses in-memory SQLite, and routes email to Django's
in-memory backend. It must not be used to run collectors or production
services. Do not place real credentials in test settings or modify `.env` to
make tests pass.

## Telegram remote control

See [Telegram Remote Control v1](TELEGRAM_REMOTE_CONTROL.md) for
`python manage.py telegram_bot`, authorization, `/help`, `/screen`, `/status`,
`/report`, the systemd template, and desktop configuration. Its tests mock Telegram,
report queries and scrot; do not run live screenshots during automated verification.
