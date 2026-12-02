#!/bin/sh
# Lance une collecte des cours puis l'agent d'alerte.
# A appeler par cron (voir crontab.example).
set -eu
cd "$(dirname "$0")"
if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi
python3 scraper.py
python3 alert_agent.py --config config.json
