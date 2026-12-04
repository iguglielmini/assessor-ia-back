# 0014. Avisos de transbordo por consulta periódica, deduzidos do estado e sem conteúdo

- Estado: Aceita
- Data: 2026-12-04

## Contexto

Funcionário, gerente e administrador precisam saber, em qualquer tela, quando uma conversa precisa
de uma pessoa: entrou na fila, foi transferida direto para alguém ou o cliente escreveu numa conversa
já em atendimento. Até aqui isso só aparecia dentro da tela Conversas, e quem recebia uma
transferência direta não ficava sabendo.

Forças em jogo:

- a API roda numa réplica e o front já atualiza a caixa por consulta a cada 10 s;
- WebSocket ou SSE pedem conexão aberta por pessoa e, com mais de uma réplica, um barramento (Redis);
- notificação do navegador aparece fora do app, inclusive com a tela bloqueada (LGPD: não pode levar
  o conteúdo da conversa);
- "o que precisa de mim" muda com o estado da conversa; uma tabela de avisos teria de ser mantida em
  sincronia com cada transição.

## Decisão

- Uma rota, `GET /conversations/attention`, devolve o que precisa de quem está logado. Ela é
  **deduzida do estado** (modo, responsável, último transbordo e última mensagem), sem tabela nova:
  `queue` (fila, todos), `awaiting_reply` (última mensagem do cliente, só quem atende) e `assigned`
  (transferida por outra pessoa, sem mensagem desde então, só quem recebeu).
- O aviso é **pessoal**: quem vê todas as conversas também só é avisado da fila e das suas.
- **Sem conteúdo**: nem texto de mensagem nem a nota do transbordo; só contato, canal, motivo,
  origem e quem pediu.
- O front consulta a cada 10 s no layout do app (também com a aba em segundo plano) e avisa quando
  uma conversa **entra** num desses estados: número no menu e no título da aba, aviso na tela e,
  se a pessoa ligar neste navegador, notificação do sistema (só com a aba escondida) e um som.
  A primeira leitura depois de abrir o app não avisa, só mostra o número.

## Consequências

- Ganha: nada novo para sincronizar; funciona igual com a API simulada; a regra fica num lugar só
  (`InboxService.attention`) e é testada com fakes.
- Perde:
  - até 10 s de atraso no aviso e uma consulta a mais por pessoa a cada 10 s;
  - não existe "lido": uma conversa na fila continua contando até alguém assumir, e o aviso de
    transferência some quando alguém escreve, não quando a pessoa abre;
  - quem está sem o app aberto não é avisado (e-mail, WhatsApp ou Telegram da equipe ficam para depois);
  - a regra de `assigned` depende de a nota e a apresentação de quem recebe serem gravadas no mesmo
    instante do transbordo (menos de 1 s).

## Quando rever

- Com mais de uma réplica ou muita gente conectada: trocar a consulta por SSE com um barramento
  (Redis), mantendo o mesmo formato de item.
- Se a operação pedir aviso fora do app ou "marcar como lido": uma tabela de avisos por pessoa,
  escrita nas transições do `InboxService`.
