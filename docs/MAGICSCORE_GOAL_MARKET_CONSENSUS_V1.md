# Magicscore Goal Market Consensus v1

Frozen at: 2026-09-15T12:22:25+03:00
Prospective cohort starts after MagicscorePredictionSnapshot id: 253

## Source model

Magicscore v0.9.1 frozen prospective snapshots.

The underlying prediction model, weights, features, artifacts and
high-confidence threshold are not changed by this experiment.

## Markets

- Over/Under 2.5
- Both Teams To Score (Yes/No)

## Model components

- Attack/Defense Poisson
- SOS Poisson

Direct 1X2 is not used because it does not produce goal lambdas.

## Market data

A bookmaker snapshot is eligible only when:

- captured_at <= MagicscorePredictionSnapshot.generated_at
- odds age <= 24 hours
- complete two-way market is available

Bookmaker margin is removed separately for each bookmaker.

Market consensus is the median fair probability across eligible bookmakers.

## Signal rule

A signal exists only when:

1. Attack/Defense and SOS select the same side.
2. Attack/Defense edge >= 0.05.
3. SOS edge >= 0.05.

Signal strength:

    min(edge_AD, edge_SOS)

No thresholds may be changed during the prospective cohort.

## Evaluation

Each signal is evaluated with:

- 1 unit flat stake
- median available bookmaker odds
- accuracy
- profit/loss
- ROI
- number of settled signals

Results are reported separately for:

- Over 2.5
- Under 2.5
- BTTS Yes
- BTTS No

## Exploratory data

All snapshots up to and including id 253 are exploratory.

They may be displayed for reference but MUST NOT be included in the
confirmatory prospective performance of Goal Market Consensus v1.

## Modification policy

Any modification of:

- 24-hour freshness limit
- 5 percentage point edge threshold
- consensus rule
- component selection
- bookmaker aggregation
- market selection

creates a new experiment/version rather than modifying v1.
