# Architecture

Football Predictor / Magicscore separates provider collection, the canonical
football domain, and prediction workflows. The existing high-level flow and
the intended presentation layers are:

```text
External Providers
        ↓
data_collector
        ↓
RawMatchData / canonical football entities
        ↓
normalization
        ↓
features / prediction services
        ↓
predictions
        ↓
future application service layer
        ↓
future REST API
        ↓
Web / Android
```

## Application responsibilities

### `football`

The canonical football domain owns teams, tournaments, seasons, matches,
external-provider identity mappings, provider-response audit data such as
`RawMatchData`, normalization, and reusable football feature services.
Canonical relationships and raw-source traceability belong here rather than in
presentation code.

### `data_collector`

The collection layer owns integrations with external providers and the
pipelines that acquire and store their data. It is responsible for provider
protocols, quotas and pacing, cursor semantics, challenge handling, batch
limits, and timezone-aware collection. Provider responses flow into raw and
canonical storage; collectors do not become presentation endpoints.

### `predictions`

The prediction layer owns prediction workflows, datasets, research,
evaluation, feature consumption, model execution, and auditable prediction or
bet snapshots. Pre-match work must use only information available before
kickoff and must preserve feature and model reproducibility.

## Presentation boundaries

Future REST, Web, and Android code must build on an application service layer
that uses the existing domain and prediction services. It must not:

- call SofaScore directly;
- call API-Football directly;
- call OddsPapi directly;
- query PostgreSQL from Android;
- duplicate prediction algorithms in serializers or views; or
- rewrite `RawMatchData` for presentation purposes.

`RawMatchData` remains the provider-response audit and source-of-truth layer.
Presentation-specific transformations should be derived downstream without
altering stored provider responses.

FP-001 documents these boundaries only; it does not restructure the existing
applications or introduce an API or application service implementation.
