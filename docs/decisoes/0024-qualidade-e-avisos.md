# 0024. Qualidade por assistente, números por versão e avisos

- Estado: Aceita
- Data: 2026-12-12

## Contexto

Depois do raio-x de uma resposta (decisão 0023), faltava a visão do conjunto para quem administra a
empresa: como cada assistente está indo, se a última publicação melhorou ou piorou e quando algo sai
do normal. Os dados já estavam gravados em `agent_runs` e `llm_usage`.

## Decisão

- **Qualidade por assistente** (`GET /reports/agents?period=`, `agents:manage`): atendimentos,
  resolução sem a equipe e a do período anterior, motivos de transbordo, tempo (mediana e p95),
  falhas e custo em reais. A linha "Recepção sozinha" junta o que nenhum assistente atendeu e o custo
  das etapas em comum. Abaixo de 10 atendimentos a tela diz que é cedo para concluir.
- **Números por versão** (`GET /reports/versions`, `agents:manage`): somados no banco, por
  `agent_runs.version`, sem o simulador. A comparação com a versão anterior só aparece quando as duas
  têm pelo menos 20 atendimentos.
- **Avisos** (`GET /reports/alerts`): limites fixos, só no dashboard, por enquanto.
  - Última hora: pelo menos 3 falhas e 20% dos atendimentos (crítico); modelo reserva em 30% das
    chamadas, com no mínimo 10 (aviso); p95 acima de 15 s, com no mínimo 10 atendimentos (aviso).
  - A versão no ar resolve 10 pontos a menos que a anterior (aviso).
  - Orçamento: 80% do limite ou previsão acima dele (aviso); limite atingido (crítico). A previsão é
    a mesma da tela de IA.
  - Quem edita os agentes vê os de funcionamento; quem vê o uso de IA, os de orçamento.
  - Cada aviso tem um `id` estável enquanto for o mesmo problema (hora, versão ou mês). A tela usa
    para lembrar que a pessoa dispensou, só na sessão do navegador.
- O backend manda códigos e números; o texto fica no front.

## Consequências

- Nenhuma migração: tudo sai do que já era gravado.
- Os limites estão em constantes no serviço do Painel. Se começarem a gerar ruído, viram
  configuração por empresa.

## Quando rever

Quando o administrador precisar ser avisado fora do dashboard (e-mail ou WhatsApp): aí entram fila,
envio e controle de repetição.
