#!/bin/sh
set -eu

: "${POSTGRES_DB:?POSTGRES_DB is required}"
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${AI_GOLD_DB_PASSWORD:?AI_GOLD_DB_PASSWORD is required (fail closed)}"

AI_GOLD_DB_USER="${AI_GOLD_DB_USER:-ai_gold_reader}"
AI_GOLD_DB_STATEMENT_TIMEOUT_MS="${AI_GOLD_DB_STATEMENT_TIMEOUT_MS:-5000}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -f "$SCRIPT_DIR/migrations/20261209_ai_gold_reader.sql"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v ai_user="$AI_GOLD_DB_USER" \
  -v ai_password="$AI_GOLD_DB_PASSWORD" \
  -v db_name="$POSTGRES_DB" \
  -v timeout_ms="${AI_GOLD_DB_STATEMENT_TIMEOUT_MS}ms" <<'EOSQL'
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'db_name', :'ai_user') \gexec
SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', :'ai_user', :'ai_password') \gexec
SELECT format('ALTER ROLE %I SET statement_timeout = %L', :'ai_user', :'timeout_ms') \gexec
EOSQL
