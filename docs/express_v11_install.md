# Magicscore Express Router v1.1 — installation and acceptance

## Scope

Additive research-only module. Requires the existing **frozen Pairwise v2**
prospective parent, candidate matrix T24, and **unmodified v1 freeze**.
Does not edit database, v1 files, product API, Telegram bot, website,
collector services, releases, or systemd. It **does not post bets**.

Policy: selected 1X2 H/A, 1.30–1.50 per leg inclusive, 2–3 legs,
combined >=2.00. No `one express/day` limit. A match is used no more than
once in a *single daily v1.1 portfolio*, including across its 2/3-leg
subgroups. Existing recorded expressions are never replaced. If too few
candidates exist, no expression is made.

Selection is deterministic disjoint matching, not an asserted model of
probability or expected value: actual calibrated selection probabilities
and executable prices were not supplied in the audit archive. Never
advertise these as validated Safe/Value picks. The 1.20–1.29 exception is
NOT enabled without an explicit calibrated-signal definition.

## Install on the local working tree

**Do not reset, stash, checkout or merge the active uncommitted project.**
After downloading `magicscore_express_v11_patch.zip`, use the terminal:

```bash
cd /data/projects/football_predictor
source .venv/bin/activate
unzip -l ~/Downloads/magicscore_express_v11_patch.zip
# Change the Downloads path if the file was saved elsewhere.
unzip -n ~/Downloads/magicscore_express_v11_patch.zip -d .
python -m unittest -v predictions.test_express_router_v11
python manage.py check
```

**NOTE:** `unzip -n` will not overwrite any existing path. If a destination
file already exists, inspect it manually instead of forcing overwrite.

### One-time freeze after tests pass

```bash
python manage.py freeze_magicscore_express_router_v11
sha256sum artifacts/model_arena/express_router_v1_1/prospective_freeze.json
cat artifacts/model_arena/express_router_v1_1/prospective_freeze.sha256
```

The freeze's timestamp defines the new prospective cohort. Parent
decisions before that timestamp do not qualify. NEVER delete or rewrite
frozen policy files to re-run a backtest. Old v1 evidence remains separate.

### Initial safe diagnostics

```bash
python manage.py collect_magicscore_express_router_v11 --dry-run
python manage.py collect_magicscore_express_router_v11
python manage.py settle_magicscore_express_router_v11 --dry-run
python manage.py settle_magicscore_express_router_v11
python manage.py report_magicscore_express_router_v11
```

For recurring collection, run **after** Pairwise v2 candidate generation,
and for settlement run **after** Pairwise v2 settlements. First observe
several daily cycles; this patch intentionally does not add/start timers.

## Artifacts

All new research state under `artifacts/model_arena/express_router_v1_1/`:

- `prospective_freeze.json` and `prospective_freeze.sha256` — immutable policy;
- `prospective_leg_evaluations.jsonl` — candidate eligibility evidence;
- `prospective_expresses.jsonl` — timestamped, immutable slip compositions;
- `prospective_settlements.jsonl` — one row per unique `express_id`;
- `prospective_report.json`, `.txt` — performance and daily clustering.

The `combined_odds` are historic candidate-matrix **median reference** odds,
not bookmaker-confirmed executable odds. Settlement follows the common
void-leg-at-1.0 simulated payout rule; actual bookmaker rules may differ.

## Guardrails / limitations

- No historical construction, no picks built after earliest kickoff.
- Timezone UTC input and Kyiv-calendar grouping are explicit.
- Parent and control v1 freeze checksums must match; no silent policy drift.
- A missing candidate matrix row is retried before kickoff.
- No model probability/edge in supplied verified schema. Portfolio selection
  is *provisional*, and product promotion requires calibrated p, price
  validity, evidence of value, better exposure controls, and prospective tests.
- Multiple no-overlap parlays on the same day still share systematic risks;
  evaluate by **days**, not only by parlay count.
- No real money orders and no product publishing.

## Rollback

No systemd or web changes. Simply stop calling v1.1 commands. To preserve
reproducibility, retain its ledger/freeze, do not delete or reinitialize.
