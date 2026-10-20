# PRO Analytics 2.0 — parallel alternatives, same genuine future fixtures

**Design locked on 2026-10-20, before the new cohort.** Do not change model
definitions or select winners after seeing results from this cohort.

## Why and what

Instead of waiting for SOS v3 to fail and starting another long evaluation,
compare **three** precommitted distributions from saved, immutable pre-match
v0.9.1 predictions on exactly the **same** forward matches:

| Arm | Exact implementation | New training |
|---|---|---|
| Control: `SOS_V3_FROZEN_075` | 0.75× SOS 1X2-coherent goal matrix + 0.25× frozen historical FT prior matrix | None |
| Challenger: `AD_GOALS` | 1.00× independent attack/defense (`ad_lambda_home/away`) 1X2-coherent matrix | None |
| Challenger: `SOS_AD_50_50` | 0.50× SOS + 0.50× AD coherent matrices | None |

All three arms use the **same saved final 1X2 probabilities** as margins.
Consequently this experiment evaluates **goal markets and exact score**, not
whether AD improves 1X2. Both challengers are fixed upfront, *not* new
independent model training runs. SOS+AD shares data with both parent models.

The original SOS 0.75 is unchanged. Historical prior means and match identity
checksum are always loaded from the existing
`pro_sos_v3_frozen.lock.json`, with no rewrite/refit. No model artifact or
query to an external data provider is created.

## Immutable forward comparison

- Start **2026-10-21 00:00 UTC**; October 20 fixtures were already inspected
  before choosing these two candidates and therefore are excluded.
- Fixed last included fixture day **2026-11-17 UTC**; end exclusive
  **2026-11-18 00:00 UTC**. Reports during the window are descriptive, not
  an excuse to change weights or stop the test early.
- FT/FINISHED only, actual score matches settlement, canonical kickoff matches
  saved snapshot, forecast/data cutoff strictly before kickoff, artifact fit
  pre-dating frozen evaluation, one fixture at most once.
- If an arm is invalid for a match, the whole fixture is excluded from all
  arms, preserving **paired** comparisons.
- Metrics: Brier paired deltas against SOS v3 for BTTS, over 2.5, individual
  over 1.5 home and over 0.5 away; exact score paired log-loss delta.
  Negative means challenger outperforms SOS v3. Day-block 95% CI.
- Final review only after fixed time window, ≥200 matched finished matches,
  ≥14 active UTC days. Per-market league robustness needs ≥5 leagues with
  ≥50 observations each and ≤1/3 league deterioration. Failure to reach
  minimum data => INSUFFICIENT_COVERAGE, not an invented verdict.
- **No automatic selection or publication**, even if evidence looks good.

## One read-only scoring run (local collector only)

After PR integration with the frozen SOS v3 command:

```bash
python manage.py evaluate_pro_sos_v3_frozen --compare-challengers
```

The output includes the continuing SOS v3 fixed-weight metrics and the
parallel `PRO GOAL CHALLENGERS` report. The current prospectively collected
sample (Oct 20) is not a valid candidate test. On October 21 and later the
new cohort starts automatically; no model training, HTTP or additional API
quota is used. Current product site and Android API remain unchanged until
validated snapshot publication is separately approved.
