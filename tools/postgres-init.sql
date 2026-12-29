-- Executed by the PostgreSQL image only when creating its data directory.
-- Joju owns its database for migrations but cannot administer the cluster.
\set ON_ERROR_STOP on
\getenv app_role JOJU_DB_ROLE
\getenv app_password JOJU_DB_PASSWORD
BEGIN;
CREATE ROLE :"app_role" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'app_password';
ALTER DATABASE :"DBNAME" OWNER TO :"app_role";
COMMIT;
