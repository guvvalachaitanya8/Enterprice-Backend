-- ShopSphere PostgreSQL Local Setup Script (Phase 1)
-- Run as a PostgreSQL administrator (for example, 'postgres') via psql:
--   psql -U postgres -h localhost -p 5432 -f scripts/create_db.sql
--
-- IMPORTANT:
-- 1. Replace 'CHANGE_ME_STRONG_PASSWORD' with a strong unique password before running.
-- 2. Do NOT commit your real password to version control.
-- 3. shopsphere_user is intentionally NOT a superuser (least-privilege principle).

CREATE ROLE shopsphere_user
    WITH LOGIN
    PASSWORD 'CHANGE_ME_STRONG_PASSWORD'
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE;

CREATE DATABASE shopsphere_db
    OWNER shopsphere_user
    ENCODING 'UTF8';

\connect shopsphere_db

-- Required for PostgreSQL 15+ where PUBLIC no longer has CREATE on schema public.
GRANT USAGE, CREATE ON SCHEMA public TO shopsphere_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO shopsphere_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO shopsphere_user;
