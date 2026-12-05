-- Permissões de um banco da AssessorIA (rode em cada banco: assessoria, assessoria_fuzz, ...).
-- Precisa de superusuário (cria a extensão e troca o dono das tabelas). Sem senha nenhuma aqui:
-- serve para produção também. Idempotente.

-- O pgvector não é "trusted": só superusuário cria. Criada aqui, a migração 0005 (IF NOT EXISTS)
-- não precisa de superusuário.
CREATE EXTENSION IF NOT EXISTS vector;

-- Ninguém além do usuário de migração cria objeto no esquema.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO assessoria_migrator;
GRANT USAGE ON SCHEMA public TO assessoria_app;

DO $$
DECLARE
    r record;
BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO assessoria_migrator, assessoria_app', current_database());

    -- O que já existe (criado antes por outro usuário) passa a ser do usuário de migração, para as
    -- próximas migrações poderem alterar. Objetos de extensão (pgvector) ficam como estão.
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO assessoria_migrator', r.tablename);
    END LOOP;
    FOR r IN
        SELECT p.oid::regprocedure AS fn
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('ALTER FUNCTION %s OWNER TO assessoria_migrator', r.fn);
    END LOOP;
END
$$;

-- A API lê e grava linhas. Sem TRUNCATE, REFERENCES nem TRIGGER.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO assessoria_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO assessoria_app;
ALTER DEFAULT PRIVILEGES FOR ROLE assessoria_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO assessoria_app;
ALTER DEFAULT PRIVILEGES FOR ROLE assessoria_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO assessoria_app;

-- Exceções: a auditoria é só de inserção (além do gatilho da 0002) e a versão do Alembic é só leitura.
DO $$
BEGIN
    IF to_regclass('public.audit_events') IS NOT NULL THEN
        REVOKE UPDATE, DELETE ON TABLE audit_events FROM assessoria_app;
    END IF;
    IF to_regclass('public.alembic_version') IS NOT NULL THEN
        REVOKE INSERT, UPDATE, DELETE ON TABLE alembic_version FROM assessoria_app;
    END IF;
END
$$;
