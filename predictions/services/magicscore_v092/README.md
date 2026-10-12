# Magicscore 1X2 v0.9.2 research candidate

This package is isolated from the v0.9.1 production workflow. It has no recorder,
database model, API, Telegram, or deployment integration.

## Time semantics

Training reads each target's features before updating either state with its result.
Matches at the same kickoff are all scored before any of their results are applied.
Prospective inference reads only finished statistics with kickoff and statistics
creation time strictly before `as_of`; the target kickoff must be later than `as_of`.

An age is `(as_of - historical_kickoff).total_seconds() / 86400`. A negative age
raises an error. Each decay factor is `exp(-ln(2) * age_days / half_life_days)`.
The default half-lives are 60 days for rolling form and 180 days for Elo and
attack/defense. Elo shrinks toward 1500; attack and defense shrink toward zero.
The Elo update uses pre-match effective ratings. The attack/defense update uses
pre-match effective states and the original v0.9.1 update, baseline, and clamp
parameters. Neither state decays before its first match.

The rolling history retains five matches per team. Ordinary means and weighted
means use only finite values; a feature with no finite values remains NaN.
The 30/60/90-day activity counts use every prior match in each window, beyond
the five retained for form.
`raw_value_coverage` is the fraction of finite values among the rolling rows ×
the nine RAW metrics × the two for/against directions. `raw_metric_dimension_coverage`
is the fraction of those 18 metric/direction dimensions having at least one finite
value in the rolling rows. `missing_metric_fraction` is one minus RAW value coverage.
No missing football statistic is replaced with zero.

## Research workflow

The reference v0.9.1 artifact cutoff is
`2026-09-14T21:42:55.782329+00:00`. Train an immutable candidate with the same
cutoff, then compare on settled prospective snapshots recorded after it:

```bash
.venv/bin/python manage.py train_magicscore_v092 \
  --cutoff 2026-09-14T21:42:55.782329+00:00 \
  --output-dir artifacts/research/magicscore_v092_form60_elo180_ad180

.venv/bin/python manage.py benchmark_magicscore_v092 \
  --artifact-dir artifacts/research/magicscore_v092_form60_elo180_ad180 \
  --baseline-dir artifacts/production/magicscore_1x2_v0.9.1_20260915T004255+0300 \
  --development-end 2026-09-18T00:00:00+00:00 \
  --output-json artifacts/magicscore_v092_benchmark.json
```

The benchmark uses the saved v0.9.1 probabilities and evaluates v0.9.2 at
each snapshot's recorded data cutoff. It requires a matching fit cutoff and
validates both artifacts. The single default candidate was specified before
holdout evaluation. The narrow September 2026 prospective window limits any
conclusion about season-wide performance. The report records excluded snapshots
and late out-of-order statistics rows; review these before interpreting a verdict.
Multiclass Brier is the mean per-match sum of squared error across H/D/A.
H/A metrics use only actual non-draw matches and normalize `P(H)` and `P(A)`
to sum to one.
Different half-lives require a new artifact directory and matching values passed
to both the training and benchmark commands. Holdout results must not select
the half-life. The benchmark never alters production snapshots.

## Four-component ablation

`ablations.py` freezes four configurations with exactly one enabled component:
`recency`, `form-decay`, `elo-decay`, and `ad-decay`. Each manifest records all four
flags and its ordered direct/SOS schemas. The existing combined artifact remains
readable without a `candidate_config` field; new ablation artifacts require it.
The 60/180/180-day half-lives and HGB parameters are fixed for this study.

```bash
.venv/bin/python manage.py train_magicscore_v092 \
  --candidate all --cutoff 2026-09-14T21:42:55.782329+00:00 \
  --output-root artifacts/research

.venv/bin/python manage.py benchmark_magicscore_v092 --ablation-study \
  --output-root artifacts/research \
  --combined-dir artifacts/research/magicscore_v092_form60_elo180_ad180 \
  --baseline-dir artifacts/production/magicscore_1x2_v0.9.1_20260915T004255+0300 \
  --development-end 2026-09-18T00:00:00+00:00 \
  --evaluation-end 2026-09-20T00:00:00+00:00 \
  --output-json artifacts/magicscore_v092_ablation.json
```

The trainer scans the historical database once, scores simultaneous targets
before updates, and verifies identical target IDs for A/B/C/D. A/B/D share the
non-decayed Elo state; C uses decayed Elo. In evaluation, A/B/C use the ordinary
attack/defense state, while D and the combined reference use decayed state.
The development period alone determines component classifications and any next
experiment. The older holdout is labeled **EXPOSED HOLDOUT — NOT VALID FOR MODEL
SELECTION**. Matches after the evaluation end remain available for independent
prospective validation.

Normalized exponential rolling means are invariant to shifting all historical
ages by the same number of days: relative match spacing affects candidate B's
form, while inactivity by itself does not change that weighted mean.
