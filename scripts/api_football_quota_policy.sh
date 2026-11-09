# Shared API-Football ledger. The 75k paid tier is never trusted from
# configuration alone: reconcile.py must confirm it via authenticated /status
# each UTC day before DailyQuota permits a charged request.
# A smaller verified tier remains supported for safe rollback.
export API_FOOTBALL_BUDGET_MODE=LIVE_RESEARCH
export API_FOOTBALL_QUOTA_LEDGER="$PROJECT/logs/api_football_quota.json"
# Keep legacy research allocations unchanged. LIVE is hard-capped at 6,500
# only after the existing /status reconciliation verifies the 75k tier.
export API_FOOTBALL_DAILY_LIMIT="${API_FOOTBALL_DAILY_LIMIT:-75000}"
case "$API_FOOTBALL_DAILY_LIMIT" in
  75000)
    export API_FOOTBALL_QUOTA_BUDGETS='{"recent":400,"predictions":1000,"injuries":1200,"odds":600,"odds_retry":1800,"odds_m20":1200,"historical":0,"historical_repair":100,"match_center":6500,"calendar":1000}'
    ;;
  7500)
    export API_FOOTBALL_QUOTA_BUDGETS='{"recent":400,"predictions":1000,"injuries":1200,"odds":600,"odds_retry":1800,"odds_m20":1200,"historical":0,"historical_repair":100,"match_center":650}'
    ;;
  *)
    echo "SAFETY STOP: unsupported API_FOOTBALL_DAILY_LIMIT" >&2
    return 1
    ;;
esac
# Odds = daily pipeline 600 + 12 two-hour cycles * 150. All pages/HTTP retries
# and whole-command retries debit the same persistent daily allocation.
ODDS_DAILY_MAX=600
ODDS_CYCLE_MAX=150
M20_DAILY_MAX=1200
PROTECTED_RESERVE=2900  # Legacy floor; DailyQuota also protects unspent M20 allocation dynamically.
REPAIR_DAILY_MAX=100 # Explicit known gaps only; ledger protects ALL unspent live caps
SAFETY_RESERVE=1000
