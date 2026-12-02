# 0011. Recepção olha o conteúdo das bases; regras de conduta com revisão da resposta

- Estado: Aceita
- Data: 2026-12-02

## Contexto

Testando com um assistente real (um manual em PDF numa base), a recepção só chamava o assistente
quando a pergunta parecia com as **perguntas de exemplo**. Ela só via nome, intenção e exemplos,
então a intenção "Regras de Real Action" deixava de fora tudo o que o manual cobre e a confiança
ficava entre 0 e 0,6.

Também faltava um lugar para o **comportamento** de todos os assistentes (tom, o que nunca prometer,
como tratar reclamação). As "diretrizes" do roteador existiam, mas a tela não deixava claro que
valiam para todos, e nada garantia que a resposta seguisse essas regras.

Opções consideradas para as regras:

1. Uma base de conhecimento "de regras", consultada por busca. Descartada: a busca devolve só os
   trechos parecidos com a pergunta, e uma regra como "nunca prometa desconto" precisa valer
   **sempre**, mesmo quando a pergunta não fala de desconto.
2. Um agente "de regras" no grafo que responde no lugar dos outros. Descartada: duplica o trabalho
   dos assistentes e não tem o conhecimento deles.
3. Regras inteiras no prompt de cada assistente, mais um passo opcional de **revisão** da resposta.

## Decisão

- **Dicas pelo conteúdo.** Antes do roteador, `KnowledgeSearch.peek` faz uma busca (um embedding só)
  nas bases de cada assistente ativo e entrega ao roteador o trecho mais próximo de cada um
  (até 400 caracteres, com o título do documento). O prompt diz que os exemplos são só uma pista.
  Falhar a busca não derruba o atendimento: o roteador segue sem as dicas.
- **Regras de conduta** (`RouterConfig.guidelines`, até 6.000 caracteres) vão inteiras no prompt de
  todos os assistentes, como "Regras de conduta da empresa (valem sempre)". As instruções de cada
  assistente passam a ser "Como ele deve agir com o cliente".
- **Revisão** (`reviewAnswers`, ligada por padrão): depois de cada assistente, um passo da etapa
  `specialists` confere a resposta contra as regras e devolve `ok`, `rewrite` (com a resposta
  corrigida) ou `handoff`. `handoff` vira transbordo `HandoffKind.RULES` ("Regras de conduta: …")
  **mesmo que o assistente não possa transferir**: uma resposta que fere a regra não vai ao cliente.
  Se a revisão falhar, a resposta original segue e o passo registra `review_unavailable`.
- **Sugerir com IA** (`POST /agents/suggest`): lê o começo dos documentos das bases escolhidas
  (`ChunkRepository.sample`) e sugere a intenção e até 6 perguntas de exemplo.
- **Tela.** Clicar num bloco abre um resumo em modal; "Editar" leva para uma tela própria
  (`/agentes/regras`, `/agentes/recepcao`, `/agentes/novo`, `/agentes/assistentes/{id}`). As
  sugestões do simulador vêm dos exemplos dos assistentes.
- **Conversa social** (acrescentado no mesmo dia): cumprimento, agradecimento e despedida são uma
  saída do roteador (`social`), respondida pela Recepção com `outcome: greeted`, como o mock do front
  já fazia. Antes, "oi" caía em "Não entendi bem".
- **Vários assuntos viram uma resposta só** (acrescentado no mesmo dia): antes, cada assistente
  respondia no seu balão e dizia que não sabia a parte do outro. Agora eles só levantam o que os
  documentos dizem e um passo de junta escreve a resposta única, revisada uma vez. Custo igual ao de
  antes (2 assistentes + junta, no lugar de 2 assistentes + 2 revisões); o tempo aceito é de até 30 s.
- **Respostas formatadas:** parágrafos, listas e negrito em markdown simples; o front mostra sem HTML.
- **Busca pela pergunta reescrita e revisão com os trechos** (acrescentado no mesmo dia). Caso real:
  "Quando eu saio de campo?" achava trechos errados nos dois manuais (score ~0,44: bebida,
  speedloader, lista de equipes); reescrita como "quando o jogador deve sair do jogo eliminado", o
  manual certo devolvia os trechos de ferido e crítico (0,53). O assistente respondeu sem base e a
  revisão, que não recebia os trechos, mandou para a equipe dizendo que não dava para conferir.
  Mudanças:
  - antes da busca, uma chamada da etapa `router` (esforço baixo) reescreve a mensagem como consulta
    de busca, com o histórico resolvido e os termos de documento. A Recepção e os assistentes buscam
    com ela. Se falhar, a busca usa o texto do cliente;
  - a revisão recebe os trechos que a resposta usou e confere os fatos contra eles. O que não tem
    base é tirado (`rewrite`). `handoff` só quando uma regra de conduta seria ferida; pergunta ampla
    ou ambígua não é motivo;
  - pergunta ampla: o assistente responde os casos principais e termina perguntando qual é o do
    cliente;
  - a Recepção escolhe todos os assistentes cujo trecho trata do assunto, e a junta não mistura
    regras diferentes de fontes diferentes: mostra cada uma com o nome de onde vem e pergunta.
  Custo: uma chamada curta a mais por mensagem quando há bases (cerca de 1 s).
- **Dica pelo pedaço certo do trecho** (acrescentado no mesmo dia). Caso real: "o que é forfun" achou
  o trecho certo do guia de airsoft, mas a Recepção via só os 400 primeiros caracteres dele (sobre
  S.A.R. e Real Action); "For Fun" estava no meio. Agora a dica é a janela do trecho com mais palavras
  da pergunta e da consulta, comparando sem acento e sem espaços ("forfun" acha "For Fun").
  Variações que não se parecem ("4fun") ficam para um glossário da empresa, se for aprovado.

## Consequências

- Ganha: a recepção acerta perguntas que não se parecem com os exemplos; as regras valem em toda
  resposta; o cliente não recebe uma resposta que fere uma regra.
- Perde: cada mensagem faz um embedding a mais (antes do roteador) e, com a revisão ligada, uma
  chamada de modelo a mais por assistente (1 a 2 segundos e o custo dessa chamada).
- O trecho das bases passa a ir também ao roteador. Ele já sai da leitura sem CPF nem cartão
  (decisão 0006), como os trechos que vão aos assistentes.

## Quando rever

Se o custo ou a latência da revisão pesarem, rodar a revisão só quando a resposta tocar em assuntos
de risco (preço, prazo, promessa). Se as regras passarem de alguns milhares de caracteres, vale
separar por assistente ou resumir.
