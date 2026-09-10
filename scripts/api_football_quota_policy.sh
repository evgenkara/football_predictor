# BV-002A4. Sourced by both schedulers after PROJECT is set.
# Sum = 7000 requests/day; 500 of the provider's 7500 remain untouched.
export API_FOOTBALL_QUOTA_LEDGER="$PROJECT/logs/api_football_quota.json"
export API_FOOTBALL_QUOTA_BUDGETS='{"recent":400,"predictions":1000,"injuries":1200,"odds":600,"odds_retry":1800,"historical":2000}'
# Odds = daily pipeline 600 + 12 two-hour cycles * 150. All pages/HTTP retries
# and whole-command retries debit the same persistent daily allocation.
ODDS_DAILY_MAX=600
ODDS_CYCLE_MAX=150
PROTECTED_RESERVE=2900  # 2400 odds + 500 safety before daily odds
HISTORICAL_RESERVE=2300 # 1800 future retries + 500 safety; ledger also protects unspent daily odds
SAFETY_RESERVE=500
