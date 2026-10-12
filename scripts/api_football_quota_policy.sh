# Post-backfill LIVE/RESEARCH. Sourced by both schedulers after PROJECT is set.
# Live caps total 6200. Explicit repair adds at most 100; another 700 remains
# unallocated beyond the mandatory 500-request provider safety margin.
export API_FOOTBALL_BUDGET_MODE=LIVE_RESEARCH
export API_FOOTBALL_QUOTA_LEDGER="$PROJECT/logs/api_football_quota.json"
# Kept equal to archive_policy.BUDGETS by the shell-policy regression test.
export API_FOOTBALL_QUOTA_BUDGETS='{"recent":400,"predictions":1000,"injuries":1200,"odds":600,"odds_retry":1800,"odds_m20":1200,"historical":0,"historical_repair":100,"match_center":650}'
# Odds = daily pipeline 600 + 12 two-hour cycles * 150. All pages/HTTP retries
# and whole-command retries debit the same persistent daily allocation.
ODDS_DAILY_MAX=600
ODDS_CYCLE_MAX=150
M20_DAILY_MAX=1200
PROTECTED_RESERVE=2900  # Legacy floor; DailyQuota also protects unspent M20 allocation dynamically.
REPAIR_DAILY_MAX=100 # Explicit known gaps only; ledger protects ALL unspent live caps
SAFETY_RESERVE=500
