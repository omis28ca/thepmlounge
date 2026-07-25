#!/bin/sh
set -eu

: "${APP_DB_PASSWORD:?APP_DB_PASSWORD is required}"
: "${AUTHELIA_DB_PASSWORD:?AUTHELIA_DB_PASSWORD is required}"

psql --set ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set app_password="$APP_DB_PASSWORD" \
  --set authelia_password="$AUTHELIA_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', 'zbm_app', :'app_password')
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'zbm_app')\gexec

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', 'authelia', :'authelia_password')
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'authelia')\gexec

SELECT format('CREATE DATABASE %I OWNER %I', 'zbm_radio', 'zbm_app')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'zbm_radio')\gexec

SELECT format('CREATE DATABASE %I OWNER %I', 'authelia', 'authelia')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'authelia')\gexec

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL
