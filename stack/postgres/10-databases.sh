#!/bin/bash
# Runs once, when the data directory is empty: one database and one role per application.
set -euo pipefail

create() { # name, password
    psql --set ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
        --set name="$1" --set password="$2" <<'SQL'
CREATE ROLE :"name" LOGIN PASSWORD :'password';
CREATE DATABASE :"name" OWNER :"name";
REVOKE CONNECT ON DATABASE :"name" FROM PUBLIC;
SQL
}

create keycloak "$DB_KEYCLOAK_PASSWORD"
create gitea "$DB_GITEA_PASSWORD"
create mattermost "$DB_MATTERMOST_PASSWORD"
create grafana "$DB_GRAFANA_PASSWORD"

# The desk has two roles. The owner runs migrations; the application role owns nothing, so it
# can neither change the schema nor rewrite the audit log.
psql --set ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    --set owner="$DB_OWNER_PASSWORD" --set app="$DB_APP_PASSWORD" <<'SQL'
CREATE ROLE accessops_owner LOGIN PASSWORD :'owner';
CREATE ROLE accessops_app LOGIN PASSWORD :'app';
CREATE DATABASE accessops OWNER accessops_owner;
REVOKE CONNECT ON DATABASE accessops FROM PUBLIC;
GRANT CONNECT ON DATABASE accessops TO accessops_app;

\connect accessops
-- Whatever a migration creates, the application may use from the start.
ALTER DEFAULT PRIVILEGES FOR ROLE accessops_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO accessops_app;
\connect postgres

-- Reads every database for the nightly dump and changes none. It has no password until the
-- bootstrap sets the first one. From then on the desk replaces it on a schedule, signed in as
-- this same role: a role may always change its own password.
CREATE ROLE backup LOGIN;
GRANT pg_read_all_data TO backup;
GRANT CONNECT ON DATABASE keycloak, gitea, mattermost, grafana, accessops TO backup;
SQL
