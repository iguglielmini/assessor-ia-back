# 0019. Segurança da pipeline: actions por SHA, pip-audit, Trivy e Dependabot

- Estado: Aceita
- Data: 2026-12-05

## Contexto

O CI conferia lint, tipos, testes e se a imagem sobe, mas não olhava vulnerabilidades conhecidas nas
dependências nem na imagem. As actions eram referenciadas por tag (`@v6`), que pode ser reapontada para
outro código: em março de 2026, 76 das 77 tags da `aquasecurity/trivy-action` foram reescritas para
roubar segredos dos runners (GHSA-69fq-xp46-6x23).

## Decisão

- **Actions fixadas pelo SHA completo do commit**, com a versão em comentário, inclusive as oficiais.
  `permissions: contents: read` no topo; `security-events: write` só no job `docker` (envio do SARIF).
- **Dependabot** semanal para `uv`, `github-actions` e `docker`, até 5 PRs por tipo; Python espera 7
  dias depois de uma versão sair e agrupa minor e patch num PR.
- **pip-audit** (job `dependencias`, em paralelo à qualidade): audita o `uv.lock` exportado com hash,
  sem resolver de novo. Falha só com vulnerabilidade que tem correção.
- **Trivy** na imagem, entre o build e o `/health`: bloqueia CRITICAL e HIGH com correção; o mesmo scan
  vai em SARIF para a aba Security, sem bloquear.
- **Exceções só em arquivo versionado**, com motivo e data de revisão que vence (`.pip-audit-ignore`,
  `.trivyignore` com `exp:`).
- Execução semanal agendada (segunda, 9h17 UTC), para pegar CVE nova em código que não mudou.

## Consequências

- Ganha: tag reescrita não entra no CI; vulnerabilidade corrigível bloqueia o PR; exceção não vira
  esquecimento.
- Perde: atualizar action exige trocar SHA (o Dependabot faz); mais um job e cerca de um minuto a mais
  no `docker`; o scan pode ficar vermelho sem mudança nossa (imagem base desatualizada), o que pede ação.
- O pip-audit é instalado por `uvx` com versão fixa no script, fora do `uv.lock`: o Dependabot não o
  atualiza.

## Quando rever

Se o volume de PRs do Dependabot incomodar (agrupar mais), se o repositório (hoje público) ficar
privado: aí o envio do SARIF pede `actions: read` no job `docker` e o GitHub Advanced Security, ou se a imagem base mudar de distribuição.
