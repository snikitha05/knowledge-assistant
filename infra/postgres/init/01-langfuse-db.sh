#!/bin/sh
# Creates a separate database for Langfuse (used only by the observability profile).
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE DATABASE langfuse OWNER "$POSTGRES_USER";
SQL
