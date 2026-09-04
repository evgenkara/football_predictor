# Football Predictor / Magicscore Engineering Rules

These instructions are mandatory for all Codex work in this repository. More specific task instructions may narrow the work further, but they do not waive these safety rules unless the user gives explicit authorization for the particular action.

## Role

- Codex is an implementation engineer, not the autonomous architect.
- Major architectural changes require explicit authorization.
- Inspect the relevant existing code before implementing anything.
- Prefer minimal, task-scoped changes and reuse existing services, models, and conventions.
- If multiple materially different architectural approaches exist, stop and report the options instead of silently choosing a major architecture.

## Project Architecture

Respect the existing application boundaries:

- `football` is the canonical football domain and owns canonical entities, normalization, and feature services.
- `data_collector` owns provider integrations and collection pipelines.
- `predictions` owns prediction workflows, datasets, evaluation, and research.

Future REST API, Web, and Android layers must be built on top of these existing layers. They must not duplicate provider integration, collection, normalization, feature, or prediction logic.

The intended presentation flow is:

```text
provider
  -> collection
  -> canonical/raw storage
  -> normalization
  -> features/prediction
  -> application service
  -> REST API
  -> Web / Android
```

Never make provider HTTP calls directly from REST views or serializers. Never duplicate prediction calculations in presentation code.

## Database Safety

The PostgreSQL database contains valuable historical football data. Never automatically:

- drop databases or tables;
- truncate data;
- bulk delete data;
- recreate the database;
- restore database dumps;
- run destructive SQL; or
- run destructive migrations.

Never run `scripts/sync_restore.sh` without explicit authorization.

If a schema change is required:

1. Explain why it is required.
2. Modify models only when authorized.
3. Report every migration created or required.
4. Do not apply migrations without explicit authorization.

## Collector Safety

Assume production or historical collectors may be running. Do not modify collector behavior unless the assigned task requires it.

Preserve all of the following:

- canonical `Team` / `Tournament` / `Season` / `Match` relationships;
- `External*Id` mappings;
- `RawMatchData` uniqueness by match, provider, and data type;
- `MatchStatistics` raw-source traceability;
- API-Football historical cursor semantics;
- API request quotas and pacing;
- maximum provider batch sizes;
- SofaScore challenge handling;
- UTC and timezone-aware kickoff handling; and
- normalization semantics.

## Raw Data

`RawMatchData` is the provider-response audit and source-of-truth layer. Never rewrite provider raw responses merely for presentation purposes.

## External Services and Secrets

External providers and services include API-Football, SofaScore, OddsPapi, and Telegram.

- Do not make unnecessary live API requests.
- Do not consume API quota for ordinary tests.
- Never expose secrets or print API keys, tokens, or passwords.
- Never modify `.env` unless explicitly instructed.

## Files and Artifacts

Treat these paths as operational or generated data:

- `cache/`
- `logs/`
- `datasets/`
- `models/`
- `backups/`
- `.env`

Do not delete or mass-modify them without explicit authorization.

## Git Safety

Never automatically run:

- `git reset --hard`;
- `git clean -fd`;
- force pushes;
- history rewriting; or
- destructive checkout operations.

Do not commit or push unless explicitly requested.

## Test Safety

Existing tests may contact external APIs or PostgreSQL. Inspect tests before running them.

Prefer deterministic tests using mocks, fixtures, and isolated application logic. Never make a live SofaScore, API-Football, or OddsPapi request simply because a test does so unless explicitly authorized. Never claim tests passed unless they were actually executed.

## ML and Prediction Safety

- Pre-match models may use only information available before kickoff.
- Prevent temporal leakage and data leakage.
- Do not silently change feature schemas.
- Do not silently replace model artifacts.
- Do not silently change prediction methodology.
- Do not optimize against the final test period.

## Android

Android must communicate only with the Magicscore backend API. Android must never connect directly to PostgreSQL, SofaScore, API-Football, or OddsPapi.

## Task Discipline

For every task:

1. Inspect the relevant code.
2. Work only within the assigned scope.
3. Avoid unrelated refactoring.
4. Report unrelated issues instead of fixing them.
5. Add deterministic tests where practical.
6. Never claim tests passed unless they were actually executed.

## Stateful Codex Workflow

If `.codex/state.json` exists:

1. Read `AGENTS.md`.
2. Read `.codex/task.md`.
3. Read `.codex/state.json`.
4. Continue from recorded state instead of reconstructing completed history.
5. Read only files required for the current next action.
6. After every meaningful phase, update `.codex/state.json`.
7. Record only durable architectural decisions in `.codex/decisions.md`.
8. Keep state concise; do not copy terminal transcripts into it.

## Completion Report

Every implementation task must finish with all of these sections, including explicit `None` or `Not run` entries where applicable:

```text
SUMMARY
FILES CHANGED
DATABASE / MIGRATIONS
TESTS EXECUTED
EXTERNAL API REQUESTS
ARCHITECTURAL NOTES
ISSUES DISCOVERED
NEXT SAFE STEP
```
