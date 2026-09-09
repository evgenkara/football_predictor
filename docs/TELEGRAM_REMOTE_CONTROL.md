# Telegram Remote Control v1

The daily `send_api_football_report --status success|failure --error TEXT` command
and the read-only listener share `data_collector/services/telegram_reports.py`.
Telegram HTTP calls live only in `TelegramNotifier`; `send(text)` remains supported.
Reports preserve counters and success/failure headers. Free-form cursor and pipeline
error details are replaced by safe notices because they may contain credentials or
provider request URLs. Inspect protected local pipeline logs for details.

Configure `.env` (loaded by existing Django settings):

- `TELEGRAM_BOT_TOKEN`: bot token.
- `TELEGRAM_CHAT_ID`: expected numeric chat ID; prefer a private chat.
- `TELEGRAM_ALLOWED_USER_IDS`: comma-separated numeric sender IDs. Required for listener.

No real IDs or credentials belong in source control. Every command requires both
`message.from.id` in the allowlist and a matching chat ID. Unauthorized updates
are silently ignored. Only new ordinary message updates are processed, not edited
messages or channel posts. Run one listener per token; getUpdates cannot coexist
with a configured webhook. Existing scheduled sends may continue alongside it.

```bash
.venv/bin/python manage.py telegram_bot
```

Commands are `/help`, `/screen`, `/status`, `/report` (exact names, no bot-name suffix).
`/status` shows database availability, storage, historical progress and bot uptime.
`/report` reads stored data, with the same default success header as the scheduled
report; it does not start collection or establish the last pipeline exit status.
No command accepts executable text or modifies football data.

Polling uses a 30-second long poll, in-memory offset, bounded retry delays and
sanitized logging. SIGTERM and Ctrl-C stop the listener. SIGTERM waits for the
current bounded HTTP/capture operation to finish. Offset is not persisted: queued
updates may be processed after restart and a final unacknowledged update may repeat.

## Linux desktop / systemd

For Linux Mint / Cinnamon with an X11 session:

```bash
sudo apt install scrot
```

Capture invokes fixed `scrot` argv with no shell and a 15-second timeout. Images
use a private temporary directory, removed on success and on ordinary exceptions.
An uncatchable process kill or host crash can prevent cleanup.

Use the desktop session's `DISPLAY` and `XAUTHORITY`. Alternatively set
`MAGICSCORE_DISPLAY` and `MAGICSCORE_XAUTHORITY` in `.env`; these are fallbacks and
do not override nonempty standard variables. Determine values from the actual
logged-in desktop session; do not assume a home-directory `.Xauthority` path.
The service must run as the desktop owner and be able to read its authority file.
A missing/locked desktop session, incorrect display or Wayland may prevent capture;
scrot targets X11. Do not disable X access control to work around authentication.

`deploy/systemd/magicscore-telegram-bot.service` is an uninstalled example using the
existing `/data/projects/football_predictor/.venv` convention. Replace `User=CHANGE_ME`
and adjust paths before installation. It uses the existing `.env` as EnvironmentFile;
keep it compatible with systemd's KEY=value syntax and readable only by appropriate
users. No service installation, enablement or desktop access is performed by tests.

## Verification

```bash
.venv/bin/python manage.py test tests.safe.test_telegram_control --settings=config.settings_test
bash scripts/run_safe_tests.sh
.venv/bin/python manage.py check --settings=config.settings_test
.venv/bin/python manage.py telegram_bot --help --settings=config.settings_test
```

Tests mock HTTP, database reporting and screenshot execution. For deployment,
manually check `/help`, `/status`, `/report`, `/screen` from the authorized private
chat, denial from another user/chat, and stopping the service. A screenshot sends
whatever is visible on the desktop; prepare the screen before this manual check.
