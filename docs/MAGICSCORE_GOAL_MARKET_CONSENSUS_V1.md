# Magicscore Goal Market Consensus v1

## Status

FROZEN PROSPECTIVE EXPERIMENT

Prospective confirmatory cohort starts strictly after:

    MagicscorePredictionSnapshot.id = 253

Snapshots 1–253 are exploratory and MUST NOT be included in the
confirmatory performance statistics for this experiment.

## Source model

Magicscore 1X2 v0.9.1 frozen prospective snapshots.

This experiment does not modify:

- Magicscore v0.9.1 artifacts
- features
- model weights
- HC threshold
- prediction probabilities
- prospective 1X2 protocol

Goal-market probabilities are derived read-only from the already stored
Attack/Defense and SOS Poisson lambdas.

## Markets

Two markets are included:

- Over / Under 2.5 goals
- Both Teams To Score: Yes / No

No other markets belong to Consensus v1.

## Components

Two goal-producing components are used:

- Attack/Defense Poisson
- SOS Poisson

The Direct component is excluded because it predicts 1X2 probabilities
and does not produce goal lambdas.

## Score distribution

Goal-market probabilities are reconstructed using independent Poisson
score distributions with:

    MAX_GOALS = 12

The resulting score matrix is normalized before market probabilities
are derived.

## Market data eligibility

Only bookmaker odds that existed before the Magicscore prediction may
be used.

Required conditions:

    odds.captured_at <= prediction.generated_at

and:

    prediction.generated_at - odds.captured_at <= 24 hours

Odds newer than the prediction are forbidden.

Odds older than 24 hours are excluded.

## Bookmaker fair probabilities

Bookmaker margin is removed separately for each bookmaker.

For each outcome:

    raw_probability = 1 / decimal_odds

Then:

    fair_probability =
        raw_probability / sum(raw_probabilities)

Market consensus is the median fair probability across bookmakers.

The consensus probabilities are normalized after median aggregation.

## Frozen signal rule

A Goal Market Consensus v1 signal exists only when:

1. Attack/Defense and SOS select the same market side.
2. Attack/Defense edge >= 5 percentage points.
3. SOS edge >= 5 percentage points.

Where:

    edge =
        model_probability - market_fair_probability

Signal strength is:

    min(AD_edge, SOS_edge)

## Evaluation

Every qualifying signal is evaluated using:

- flat stake: 1 unit
- median available bookmaker decimal odds
- accuracy
- total stake
- profit/loss
- ROI
- number of signals
- number settled/pending

Results are reported separately for:

- Over 2.5
- Under 2.5
- BTTS Yes
- BTTS No

## Exploratory sample

Everything observed through snapshot 253 is exploratory.

Those observations were used while defining the experiment and therefore
must never be presented as confirmatory evidence for Consensus v1.

## Modification policy

The following are frozen for v1:

- snapshot boundary: 253
- odds freshness: <= 24 hours
- AD + SOS agreement requirement
- minimum AD edge: 5 percentage points
- minimum SOS edge: 5 percentage points
- market consensus methodology
- bookmaker-margin removal methodology
- MAX_GOALS = 12
- markets included
- flat-stake evaluation

Changing any of these rules requires a new experiment version rather
than modifying Consensus v1.

Examples:

    Goal Market Consensus v1.1
    Goal Market Consensus v2

The v1 prospective record must remain reproducible.
