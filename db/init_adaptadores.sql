-- Provisiona o banco dos adaptadores de domínio (idempotente: roda a cada `make up`).
-- Rodado pelo serviço db-init do compose, como superusuário, com:
--   psql -v senha=<ADAPTERS_DB_PASSWORD> -v banco_gateway=<POSTGRES_DB> -f init_adaptadores.sql
--
-- Privilégio mínimo: o papel `adaptadores` é dono só do banco `adaptadores` e não
-- conecta no banco do LiteLLM (onde ficam as virtual keys).
\set ON_ERROR_STOP on

SELECT format('CREATE ROLE adaptadores LOGIN PASSWORD %L', :'senha')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'adaptadores') \gexec

-- mantém a senha em dia com o .env
SELECT format('ALTER ROLE adaptadores PASSWORD %L', :'senha') \gexec

SELECT 'CREATE DATABASE adaptadores OWNER adaptadores'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'adaptadores') \gexec

REVOKE ALL ON DATABASE adaptadores FROM PUBLIC;
SELECT format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', :'banco_gateway') \gexec
