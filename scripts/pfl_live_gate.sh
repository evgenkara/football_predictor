#!/usr/bin/env bash
set -euo pipefail
cd /data/projects/football_predictor

/data/projects/football_predictor/.venv/bin/python \
  manage.py pfl_live_gate | grep -q '^ALLOW:'
