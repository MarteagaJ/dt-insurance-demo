-- Creates one database per DB-backed service (docs/ARCHITECTURE.md §3, DB_NAME).
-- Runs once on an empty data directory via /docker-entrypoint-initdb.d (docker compose,
-- Helm StatefulSet). It is idempotent, so it can also be run against an external
-- database such as RDS:  psql "host=... user=lakeside dbname=postgres" -f init.sql
-- The owner role is the connecting role (POSTGRES_USER, `lakeside` by default).

SELECT format('CREATE DATABASE %I OWNER %I', db, current_user)
FROM unnest(ARRAY[
  'customercore',
  'customermanagement',
  'customerselfservice',
  'policymanagement',
  'claims',
  'billing'
]) AS db
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = db)
\gexec
