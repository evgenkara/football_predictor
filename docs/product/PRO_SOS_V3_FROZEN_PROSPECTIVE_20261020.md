# SOS v3 — locked 0.75; forward-only qualification

**Scope:** purely local, read-only scoring for genuinely new saved `PROSPECTIVE`
v0.9.1 forecasts. This is **not** a new model, another alpha search, or a
production market rollout. It makes the outcome of PR #115 actionable.
PRO goal markets stay `UNAVAILABLE` until independent validation qualifies.

## Frozen scientific protocol

- Freeze the SOS joint-score mixture at **0.75** (historical score prior **0.25**).
  The value is explicit product/research policy, **never recalculated**.
- Historical FT/FINISHED match results strictly **before 2026-09-15 00:00 UTC**
  form a one-time baseline. Calibration was Sep 15–Oct 5 (21 UTC days); the
  older untouched test was Oct 6–19 (14 UTC days). Do not relabel those
  samples as new prospective evidence.
- New test matches have kickoff **on or after 2026-10-20 00:00 UTC**.
  Only genuine saved v0.9.1 predictions generated with all data cutoffs before
  kickoff, a model fit cutoff no later than freeze, matched immutable fixture
  identity, FT/FINISHED status and matching settlement score can enter.
  One fixture counts once.
- Baseline is saved once as a local JSON lock (created O_EXCL, no overwrite),
  with historical identity/score digest and fixed parameters. Later reports
  **only load the lock**, never re-read history or select alpha.
- Brier differences for BTTS, over 2.5 and both specified individual totals
  use locked pre-calibration prevalence. Exact-score NLL difference uses a
  locked pre-calibration independent Poisson baseline. Negative is better.
  Deterministic 95% bootstrap resamples whole UTC fixture days.
- Until **200 new settled matches and 14 active UTC days**, report
  `COLLECTING_NEW_MATCHES`. At least five leagues with 50+ matches each and
  no more than 1/3 worsening are also needed per market. Passing the
  shadow gate **never** enables automatic publication.

## One-time start (local collector DB only; never on VPS)

Run in the tested checkout with the local PostgreSQL source:

```bash
python manage.py test predictions.test_pro_sos_v3_frozen predictions.test_pro_goal_temporal_validation
python manage.py evaluate_pro_sos_v3_frozen --freeze
python manage.py evaluate_pro_sos_v3_frozen
```

The lock defaults to
`artifacts/model_arena/pro_sos_v3_frozen.lock.json`; back it up before
changing local worktrees. **Do not delete or regenerate it to improve results.**
For further observation:

```bash
python manage.py evaluate_pro_sos_v3_frozen --through 2026-11-03
```

Read-only DB operations; no external HTTP, migration, VPS changes, or
new quota consumption. The one allowed local filesystem write is initial
creation of the frozen prior manifest. Output includes the lock checksum,
new sample coverage, global/league loss deltas, confidence intervals, and
explicit `MODEL_PUBLICATION=0`.

If a first lock cannot be constructed from older verified results, the
command fails closed. There is no automatic alternative window or refit.
