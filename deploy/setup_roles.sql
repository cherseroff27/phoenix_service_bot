-- Run only against the dedicated production database as the bootstrap admin.
-- Passwords are read from the environment, not passed on the command line.
\getenv owner_password PHOENIX_OWNER_PASSWORD
\getenv app_password PHOENIX_APP_PASSWORD
SELECT format('CREATE ROLE phoenix_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L', :'owner_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'phoenix_owner') \gexec
SELECT format('CREATE ROLE phoenix_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'phoenix_app') \gexec
ALTER DATABASE phoenix_service_db OWNER TO phoenix_owner;
REVOKE ALL ON DATABASE phoenix_service_db FROM PUBLIC;
GRANT CONNECT ON DATABASE phoenix_service_db TO phoenix_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO phoenix_app;
ALTER DEFAULT PRIVILEGES FOR ROLE phoenix_owner IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO phoenix_app;
ALTER DEFAULT PRIVILEGES FOR ROLE phoenix_owner IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO phoenix_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO phoenix_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO phoenix_app;
