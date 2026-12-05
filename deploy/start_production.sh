#!/bin/sh
# First installation / explicit start. Do not use for unattended schema upgrades.
set -eu
cd "$(dirname "$0")/.."
python3 -m scripts.prepare_production_env check
test -s constraints.production.txt || { echo 'Missing constraints.production.txt' >&2; exit 1; }
docker compose --env-file .env.production -f compose.production.yml config --quiet
docker compose --env-file .env.production -f compose.production.yml build bot
docker compose --env-file .env.production -f compose.production.yml up -d --no-build
docker compose --env-file .env.production -f compose.production.yml ps -a
