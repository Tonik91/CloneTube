#!/bin/sh
set +x
set -eu

export PGPASSWORD
PGPASSWORD=$(cat /run/secrets/db_admin_password)
export DB_OWNER_PASSWORD DB_APP_PASSWORD
DB_OWNER_PASSWORD=$(cat /run/secrets/db_owner_password)
DB_APP_PASSWORD=$(cat /run/secrets/db_app_password)
if ! psql --no-psqlrc --no-password -v ON_ERROR_STOP=1 \
        -h postgres -U clonetube_admin -d clonetube >/dev/null 2>&1 <<'SQL'
SET log_min_error_statement = 'panic';
SET log_statement = 'none';
SELECT pg_advisory_lock(hashtext('clonetube-create-database-roles'));
\getenv owner_password DB_OWNER_PASSWORD
\getenv app_password DB_APP_PASSWORD
SELECT format('CREATE ROLE clonetube_owner LOGIN PASSWORD %L', :'owner_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'clonetube_owner') \gexec
SELECT format('CREATE ROLE clonetube_app LOGIN PASSWORD %L', :'app_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'clonetube_app') \gexec
ALTER DATABASE clonetube OWNER TO clonetube_owner;
REVOKE ALL ON DATABASE clonetube FROM PUBLIC;
GRANT CONNECT ON DATABASE clonetube TO clonetube_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
SQL
then
    echo 'PostgreSQL role initialization failed' >&2
    exit 1
fi
