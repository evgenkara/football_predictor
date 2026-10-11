# Instructions for assistants and coding agents — Magicscore

**Read [ROADMAP.md](ROADMAP.md) first for milestones, dependencies and acceptance gates.**

**Read [MAGICSCORE_DEVELOPMENT.md](MAGICSCORE_DEVELOPMENT.md) completely before making changes.** It is the canonical project brief: product goals, LIVE and calendar responsibilities, architecture, data locations, quota policy, branches, testing and deployment.

Operational rules:
1. Ship tested working product improvements instead of proposing endless audits. Prefer minimal changes to the existing pipeline and report the actual result.
2. Be precise about environments: the live local collector runs code from `/data/projects/football_predictor` (current checkout `web-foundation-v1`); Alpha worktree is `/data/staging/magicscore-alpha-0.1`; the live website runs the VPS release under `/opt/magicscore/app`. A GitHub commit alone does not update either runtime.
3. PostgreSQL is **not stored in Git**. The workstation collector database and VPS product database are separate; Product Sync and LIVE Delta transfer selected records. Verify actual database connection and systemd drop-ins on the hosts.
4. LIVE must cover **all eligible matches** fairly: calendar, minute/score/status, events, statistics, lineups as data permits. `fixtures?live=all` does not supply complete team statistics; use `fixtures/statistics` with quota-aware fair scheduling. Never overwrite useful data with synthetic empty responses.
5. Respect the shared API-Football daily quota (last verified 7500 requests/day, safety reserve 500), protect existing M20 and calendar consumers, use shared quota ledger, and never bypass safeguards to satisfy a demo.
6. Preserve RAW, source IDs, freshness, causal timestamps, model experiment freezes, secrets and working-tree changes. Never force-push, reset hard, clean generated data or stage the entire dirty working tree.
7. For user-provided terminal commands, **never include `set -a`, `set -e`, or `set -Eeuo pipefail`** as interactive-shell setup. These options belong only inside independently executed scripts if needed.
8. Run targeted tests and deployment gates; do not say "deployed" without a real deployment. Distinguish GitHub branch, local checked-out files, actual running local service, VPS code release and database content.
9. Default language for communication: concise Russian; provide direct commands and verified results rather than narration.
10. The goal is accurate probabilistic football prediction compared with a de-vigged market baseline, broad coverage, user-centric LIVE product, and strong desktop/mobile UX. No guaranteed win rate; NO PICK is valid.

**Branch policy:** `release/alpha-0.1` holds the current collector line; `hotfix/web-live-sync-20261011` holds a separately deployed web line. Do not indiscriminately merge them. Integrate only reviewed compatible changes, then converge toward `main` as the single source-of-truth branch.

When implementation facts conflict with this document, inspect actual service definitions, deployment SHA, database connections and recent logs, then update the documentation.
