# Magicscore v0.9.1 forward-test automation

The two jobs are independent and use different lock files. They log concise start,
finish, skip, and command summaries to the systemd journal; they do not create
custom log files.

## Schedule and behavior

- Results run every 15 minutes. The job refreshes the previous UTC day's fixtures
  through the present (`recent sync -> settlement`), allowing a fixture that began
  before UTC midnight to finish afterward.
- Predictions run every hour. The job records immutable prospective predictions for
  fixtures in the next 24 hours using the production Magicscore v0.9.1 artifacts.
  Existing snapshots remain unchanged and are reported as `SKIP_EXISTING`.
- Prediction recording makes no provider API calls. Only the results job's recent
  sync consumes API-Football quota.

Generate the performance report manually when needed:

```bash
cd /data/projects/football_predictor
.venv/bin/python manage.py report_magicscore_v091
```

## systemd operations

From the repository root, install the templates, set their service account to the
current project owner, reload systemd, and enable both timers:

```bash
sudo install -m 0644 deploy/systemd/magicscore-{results-refresh,record-prospective}.{service,timer} /etc/systemd/system/
sudo sed -i "s/^User=CHANGE_ME$/User=$(id -un)/" /etc/systemd/system/magicscore-results-refresh.service /etc/systemd/system/magicscore-record-prospective.service
sudo systemctl daemon-reload
sudo systemctl enable --now magicscore-results-refresh.timer magicscore-record-prospective.timer
```

Useful verification and journal commands:

```bash
systemctl list-timers magicscore-results-refresh.timer magicscore-record-prospective.timer
systemctl status magicscore-results-refresh.timer magicscore-record-prospective.timer
journalctl -u magicscore-results-refresh.service -n 100 --no-pager
journalctl -u magicscore-record-prospective.service -n 100 --no-pager
journalctl -u magicscore-results-refresh.service -f
journalctl -u magicscore-record-prospective.service -f
```
