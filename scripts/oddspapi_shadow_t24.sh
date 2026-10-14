#!/usr/bin/env bash
<<<<<<< ours
# OddsPapi permanently retired by Magicscore product decision 2026-10-12.
# Keep this legacy systemd entrypoint successful to avoid breaking an
# existing unattended service dependency. NEVER make OddsPapi HTTP calls.
# Historical RAW, migrations, models and offline tests remain untouched.
printf '%s\n' 'ODDSPAPI RETIRED: scheduled collection disabled; no HTTP or DB writes'
=======
echo "ODDSPAPI RETIRED: collection disabled"
>>>>>>> theirs
exit 0
