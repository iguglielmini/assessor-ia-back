#!/usr/bin/env bash
# Audita as dependências Python travadas no uv.lock contra vulnerabilidades conhecidas (pip-audit).
# É o mesmo comando no CI (job `dependencias`) e na máquina (`make audit`).
#
# - Exporta exatamente o que está no uv.lock (com os grupos de desenvolvimento), com hash, para um
#   arquivo temporário. Com hash e --disable-pip, o pip-audit não resolve nada de novo: audita só o
#   que está no arquivo. Se alguém tirar os hashes, o pip-audit recusa em vez de resolver sozinho.
# - Falha só quando a vulnerabilidade já tem versão corrigida. Sem correção, avisa e segue
#   (não há o que atualizar; o Dependabot abre o PR quando a correção sair).
# - Exceções só pelo .pip-audit-ignore (ID, data de revisão e motivo). Exceção vencida faz falhar.
set -euo pipefail

# Versão fixa: atualizar à mão, conferindo as notas da versão (o Dependabot não vê esta linha).
PIP_AUDIT_VERSION="2.10.1"
IGNORE_FILE=".pip-audit-ignore"

cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# --- Exceções -----------------------------------------------------------------------------------
hoje="$(date +%F)"
ignorar=()
excecoes=0
erro_excecao=0
if [ -f "$IGNORE_FILE" ]; then
  while IFS= read -r linha || [ -n "$linha" ]; do
    linha="${linha%%$'\r'}"
    case "$linha" in '' | \#*) continue ;; esac
    read -r id data motivo <<<"$linha"
    if [ -z "${motivo:-}" ] || ! [[ "$data" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
      echo "::error file=$IGNORE_FILE::Linha fora do formato '<ID> <AAAA-MM-DD> <motivo>': $linha"
      erro_excecao=1
      continue
    fi
    if [[ "$data" < "$hoje" ]]; then
      echo "::error file=$IGNORE_FILE::Exceção $id venceu em $data: reveja (atualize, renove a data com novo motivo ou apague)."
      erro_excecao=1
      continue
    fi
    echo "Exceção ativa: $id (rever até $data): $motivo"
    ignorar+=(--ignore-vuln "$id")
    excecoes=$((excecoes + 1))
  done <"$IGNORE_FILE"
fi
if [ "$erro_excecao" -ne 0 ]; then
  exit 1
fi

# --- Exporta o lock e audita ----------------------------------------------------------------------
uv export --locked --no-emit-project --all-groups --format requirements.txt --quiet \
  -o "$tmp/requirements.txt"

set +e
uvx "pip-audit@${PIP_AUDIT_VERSION}" \
  -r "$tmp/requirements.txt" \
  --disable-pip \
  --strict \
  --progress-spinner off \
  --format json --output "$tmp/audit.json" \
  ${ignorar[@]+"${ignorar[@]}"}
status=$?
set -e

# pip-audit sai com 1 quando acha vulnerabilidade; qualquer outra coisa sem o JSON é erro de execução.
if [ ! -s "$tmp/audit.json" ]; then
  echo "::error::O pip-audit não rodou (saída $status)."
  exit 1
fi

# --- Relatório ------------------------------------------------------------------------------------
achados="$(jq -r '.dependencies[] | select(.vulns | length > 0) | .name as $n | .version as $v
  | .vulns[] | [$n, $v, .id, ((.aliases // []) | join(" ")), ((.fix_versions // []) | join(" "))] | @tsv' \
  "$tmp/audit.json" | sort -u)"
total_pacotes="$(jq '.dependencies | length' "$tmp/audit.json")"

com_correcao="$(printf '%s\n' "$achados" | awk -F'\t' 'NF && $5 != ""')"
sem_correcao="$(printf '%s\n' "$achados" | awk -F'\t' 'NF && $5 == ""')"

relatorio() {
  echo "## Dependências Python (pip-audit $PIP_AUDIT_VERSION)"
  echo
  echo "$total_pacotes pacotes do uv.lock auditados; $excecoes exceção(ões) do $IGNORE_FILE em uso."
  if [ -z "$achados" ]; then
    echo
    echo "Nenhuma vulnerabilidade conhecida."
    return
  fi
  echo
  echo "| Pacote | Versão | ID | Também conhecida como | Corrigida em |"
  echo "|---|---|---|---|---|"
  printf '%s\n' "$achados" | awk -F'\t' 'NF { printf "| %s | %s | %s | %s | %s |\n", $1, $2, $3, $4, ($5 == "" ? "sem correção" : $5) }'
}

relatorio
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  relatorio >>"$GITHUB_STEP_SUMMARY"
fi

if [ -n "$sem_correcao" ]; then
  echo "::warning::Há vulnerabilidade sem versão corrigida (veja a tabela). Não bloqueia; acompanhe a correção."
fi
if [ -n "$com_correcao" ]; then
  echo "::error::Há vulnerabilidade com versão corrigida. Atualize o pacote (uv lock --upgrade-package <nome>) ou registre uma exceção justificada no $IGNORE_FILE."
  exit 1
fi
if [ "$status" -ne 0 ] && [ -z "$achados" ]; then
  echo "::error::O pip-audit falhou (saída $status) sem apontar vulnerabilidade."
  exit 1
fi
