#!/bin/sh
set -eu

: "${POSTGRES_DB:?POSTGRES_DB is required}"
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${AI_GOV_DB_PASSWORD:?AI_GOV_DB_PASSWORD is required (fail closed)}"

AI_GOV_DB_USER="${AI_GOV_DB_USER:-ai_governance_reader}"
AI_GOV_DB_STATEMENT_TIMEOUT_MS="${AI_GOV_DB_STATEMENT_TIMEOUT_MS:-5000}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -f "$SCRIPT_DIR/migrations/20261210_ai_governance_reader.sql"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v gov_user="$AI_GOV_DB_USER" \
  -v gov_password="$AI_GOV_DB_PASSWORD" \
  -v db_name="$POSTGRES_DB" \
  -v timeout_ms="${AI_GOV_DB_STATEMENT_TIMEOUT_MS}ms" <<'EOSQL'
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'db_name', :'gov_user') \gexec
SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', :'gov_user', :'gov_password') \gexec
SELECT format('ALTER ROLE %I SET statement_timeout = %L', :'gov_user', :'timeout_ms') \gexec
EOSQL
