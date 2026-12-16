#!/usr/bin/env bash
# Runs Flyway in Docker against the database in .env.flyway (macOS / Linux).
# Same as db/flyway.ps1. Usage (from anywhere):
#   ./db/flyway.sh info
#   ./db/flyway.sh validate
#   ./db/flyway.sh migrate
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
env_file="$root/.env.flyway"

[ -f "$env_file" ] || { echo "Missing .env.flyway - copy .env.flyway.example and fill it in." >&2; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "Docker not found. Install/start Docker Desktop." >&2; exit 1; }
[ "$#" -gt 0 ] || { echo "Usage: ./db/flyway.sh <info|validate|migrate>" >&2; exit 1; }

docker run --rm \
  --env-file "$env_file" \
  -v "$root/db/migrations:/flyway/sql:ro" \
  redgate/flyway \
  -locations=filesystem:/flyway/sql \
  -schemas=flyway \
  -defaultSchema=flyway \
  -cleanDisabled=true \
  "$@"
