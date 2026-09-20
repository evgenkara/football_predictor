# Recency A prospective research

The selected artifact is `artifacts/research/magicscore_v092_recency_aligned/`.
Its manifest freezes 379,227 reconstructed v0.9.1 target IDs, cutoff
`2026-09-14T21:42:55.782329+00:00`, and only the recency/reliability feature
component. The development-only gate is recorded in
`artifacts/magicscore_v092_recency_aligned_development.json`.

This experiment is **not active** merely because the commands exist. The first
`--commit` collector invocation atomically writes the actual activation time
to `artifacts/research/recency_a_prospective_20260920/experiment.json`. It may
pair zero rows on that first run. Only frozen v0.9.1 prospective snapshots
generated at or after that time can be paired on later runs. No old baseline
snapshot is backfilled into the clean cohort.

Run the frozen v0.9.1 prospective recorder through its existing workflow.
Then run, manually or through separately reviewed scheduling:

```bash
.venv/bin/python manage.py collect_magicscore_v092_recency_shadow --dry-run
.venv/bin/python manage.py collect_magicscore_v092_recency_shadow --commit
.venv/bin/python manage.py settle_magicscore_v092_recency_shadow
.venv/bin/python manage.py magicscore_v092_recency_shadow_status
```

The collector pairs by baseline snapshot ID and exact `data_cutoff`, writes
immutable candidate prediction fields under model version
`magicscore_1x2_v0.9.2_recency_shadow` and label `RESEARCH_SHADOW`, and never
changes the baseline. Its metadata retains artifact hashes and reliability
inputs. Repeated collection and settlement are safe.

The status command displays counts only. Do not inspect accuracy, logloss,
Brier, AUC, or subgroup performance while this cohort accumulates. The final
evaluator refuses to emit metrics until there are at least 1,000 valid settled
pairs and 75 valid settled pairs whose worst-team inactivity exceeds 90 days:

```bash
.venv/bin/python manage.py evaluate_magicscore_v092_recency_shadow
```

It writes one immutable final report and paired match-level bootstrap intervals.
No command promotes the artifact to production or schedules itself.
