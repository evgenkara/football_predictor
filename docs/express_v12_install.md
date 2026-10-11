# Magicscore Express OPEN v1.2 — PROSPECTIVE / NOT PRODUCT

## Scope

This is a new, isolated research strategy. It does **not** edit Express v1,
v1.1, Django database, customer bot, production site, or bookmaker/provider
collectors. It does not add a new timer until integration is explicitly done.

- Markets from **frozen Pairwise v2 selected outcome only**: 1X2 (H/A), OU25
  (OVER/UNDER), BTTS (YES/NO). No Double Chance yet, because no verified
  Pairwise v2 selected/settled state exists for that market.
- Leg odds ≥1.30, **no upper bound**. Combined odds ≥2.00. Two or three legs.
- Unlimited disjoint combinations if valid independent fixtures are available
  for the same Kyiv calendar day, no match reused within the portfolio.
- Prices are historical matrix reference median quotes (1X2 T24; goal
  markets use the matched goal snapshot), not executable bets.
- OPEN is a descriptive market-selected shadow, **not a VALUE signal**.
  Market implied probability is not an independently calibrated winning
  probability. No EV/SAFE/VALUE score is claimed or computed.
- Causality: frozen Pairwise decision created after the v1.2 freeze; exact
  match of `goal_state_asof` and `feature_asof`; exact match of `x1_state_asof`
  and T24 captured time where 1X2; decision precedes kickoff and observation.
  Missing/drifted matrix rows are retried while future; never backfilled.
- Settlements require parent terminal status, `settled_at` at/after kickoff,
  at/before current time. Invalid/missing source times remain pending.
- Freeze includes control v1 and v1.1 freeze digests; append-only ledgers;
  lock and idempotent handling; no automatic product promotion.

## Install without overwriting code

Check project and backup/stage if you have existing `express_router_v12` files.
From project root, extract provided archive with `unzip -n <zip> -d .`.

```bash
python -m unittest -v predictions.test_express_router_v12
python manage.py check
python manage.py audit_magicscore_express_router_v12
```

If preflight passes, do the **one-time** freeze:

```bash
python manage.py freeze_magicscore_express_router_v12
python manage.py collect_magicscore_express_router_v12 --dry-run
python manage.py settle_magicscore_express_router_v12 --dry-run
python manage.py report_magicscore_express_router_v12
```

Do not expect historic candidates to enter v1.2: pre-freeze decisions are
excluded. After freeze, the first dry-run is normally empty. Run collection
periodically only after Pairwise v2 and Candidate Matrix v1 updated.

Full integration with the existing systemd hourly cycle and Telegram should
be done only after confirming the local preflight and initial prospective
collect. No changes to the frozen policy after data collection.

## Known limitations

Research only. No verified independent calibrated probabilities or executable
quotes, so this version is not an evidence-based positive-EV portfolio.
No correlation model across games/markets; disjoint fixtures reduce direct
reuse, not shared league/team/market factors. Greedy pairing is deterministic,
not probability-optimal. Compare open strategy vs v1.1 only on common future
dates and using dependence-aware confidence intervals. Pay special attention
when high-odds legs are selected; no artificial upper odds cutoff does not
imply such selections are better.
