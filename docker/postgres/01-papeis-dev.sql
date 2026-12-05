-- Papéis do banco no ambiente LOCAL (docs/ARCHITECTURE.md, "Usuários do banco").
--
-- assessoria_migrator: dono das tabelas; só o Alembic usa (MIGRATION_DATABASE_URL).
-- assessoria_app:      o que a API usa (DATABASE_URL). Lê e grava linhas; não cria, altera nem
--                      apaga tabela, não faz TRUNCATE e não muda a auditoria.
--
-- As senhas abaixo são de desenvolvimento, como as do docker-compose. Em produção, os papéis são
-- criados com senha forte guardada no cofre de segredos, e só o 02-permissoes.sql é reaproveitado.
-- Idempotente: roda na primeira subida do volume (docker-entrypoint-initdb.d) e em "make db-roles".
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'assessoria_migrator') THEN
        CREATE ROLE assessoria_migrator LOGIN PASSWORD 'assessoria_migrator'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'assessoria_app') THEN
        CREATE ROLE assessoria_app LOGIN PASSWORD 'assessoria_app'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
    END IF;
END
$$;
