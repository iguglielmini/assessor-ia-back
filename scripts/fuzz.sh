#!/bin/sh
# make fuzz: Schemathesis contra a API, a partir do OpenAPI, autenticado como admin; falha em qualquer 500.
#
# Roda numa API só para isso (serviço api-fuzz, porta 8001) com banco descartável (assessoria_fuzz,
# recriado aqui) e sem nenhuma chave: o fuzz grava lixo e não pode chamar modelo pago, Telegram ou
# Twilio. O banco de desenvolvimento não é tocado. Fora do CI por enquanto.
#
# Variáveis: FUZZ_MAX_EXAMPLES (padrão 30 por rota), FUZZ_SEED (repete uma execução),
# FUZZ_KEEP=1 (deixa a API de pé no fim, por exemplo para o sqlmap).
set -eu

SCHEMATHESIS="schemathesis==4.35.0"
URL="http://localhost:8001"
# Administrador do seed da Aurora (lido do próprio seed; FUZZ_EMAIL e FUZZ_PASSWORD trocam).
seed_admin() { uv run --quiet python -c "from assessoria.scripts.seed import ONLY_ADMIN; print(ONLY_ADMIN[0].$1)"; }
EMAIL="${FUZZ_EMAIL:-$(seed_admin email)}"
PASSWORD="${FUZZ_PASSWORD:-$(seed_admin password)}"
REPORTS=".fuzz"

psql_db() { docker compose exec -T db psql -v ON_ERROR_STOP=1 -q -U assessoria "$@"; }

echo "Preparando o banco descartável assessoria_fuzz..."
docker compose up -d --wait db
psql_db -d postgres < docker/postgres/01-papeis-dev.sql
psql_db -d postgres -c "DROP DATABASE IF EXISTS assessoria_fuzz WITH (FORCE)" -c "CREATE DATABASE assessoria_fuzz"
psql_db -d assessoria_fuzz < docker/postgres/02-permissoes.sql

echo "Subindo a API de fuzz em $URL (migrações e seed da Aurora)..."
docker compose --profile fuzz up -d --build --force-recreate --wait api-fuzz

cookie=$(curl -fsS -c - -o /dev/null -H "Content-Type: application/json" \
  --data "{\"email\": \"$EMAIL\", \"password\": \"$PASSWORD\"}" "$URL/auth/login" |
  awk '$6 == "assessoria_session" { print $7 }')
if [ -z "$cookie" ]; then
  echo "Não consegui entrar como admin na API de fuzz." >&2
  exit 1
fi

# Fora do fuzz:
# - logout e troca de senha: encerrariam a sessão do próprio fuzz no meio;
# - chave de IA, Telegram e WhatsApp: validam a credencial no serviço de fora (rede, Twilio, Telegram).
EXCLUDE='^(logout_|set_password_|save_key_|validate_telegram_|connect_telegram_|save_twilio_|verify_whatsapp_|send_test_)'

status=0
uvx "$SCHEMATHESIS" --config-file schemathesis.toml run "$URL/openapi.json" \
  --checks not_a_server_error \
  --header "Cookie: assessoria_session=$cookie" \
  --exclude-operation-id-regex "$EXCLUDE" \
  --max-examples "${FUZZ_MAX_EXAMPLES:-30}" \
  ${FUZZ_SEED:+--seed "$FUZZ_SEED"} \
  --report junit --report-dir "$REPORTS" || status=$?

if [ "${FUZZ_KEEP:-0}" != "1" ]; then
  docker compose --profile fuzz stop api-fuzz >/dev/null
fi
if [ "$status" -ne 0 ]; then
  echo "O fuzz achou erro (veja acima e $REPORTS/). Os 500 aparecem também em: docker compose logs api-fuzz" >&2
fi
exit "$status"
