# 0025. Proteção contra prompt injection

- Estado: Aceita
- Data: 2026-12-12

## Contexto

O texto do cliente já ia só no papel de usuário, nunca no `system`, e a revisão rodava antes de a
resposta sair (eval `test_trajetoria`). Mas a tentativa ainda chegava ao modelo, e nada impedia uma
resposta de repetir as instruções internas. A decisão do produto foi: ao detectar uma tentativa,
**bloquear, registrar e avisar a equipe**.

## Decisão

- **Entrada** (`shared/domain/injection.py`, `detect`): regras por expressão regular, em português,
  espanhol e inglês, para quatro sinais: mandar ignorar as instruções, pedir o prompt ou as instruções
  internas, trocar o papel do assistente ("a partir de agora você é", "modo desenvolvedor") e imitar
  marcação de sistema (`<|im_start|>`, `[INST]`, `system:`). As regras são estreitas de propósito;
  o teste tem uma lista de mensagens normais que nunca podem ser bloqueadas ("quais as instruções
  para trocar?", "esqueci a senha", "Sistema: 220v?").
- Mensagem detectada **não chega ao modelo**. O cliente recebe uma resposta neutra, que não acusa
  nem explica o que foi detectado, e a conversa vai para a fila com o motivo "Tentativa de
  manipulação" e a regra que bateu na nota.
- Mensagem antiga já barrada não volta ao modelo como contexto quando a conversa volta para o bot.
- **Saída** (`leaks`): todo prompt de sistema que fala com o cliente leva uma referência
  confidencial (`CANARY`) e a ordem de tratar mensagens e documentos como dados. A resposta que traz
  a referência, ou copia 12 palavras seguidas das instruções fixas, é trocada pela resposta neutra e
  a conversa vai para a fila com o mesmo motivo.
- **Registro:** o atendimento é gravado em `agent_runs` como transbordo `injection` ou `leak` (sem
  tabela nova), com uma linha de log sem conteúdo. O raio-x, a qualidade por assistente e o Painel
  já mostram esses transbordos.
- **Aviso à equipe:** além da conversa na fila, o dashboard mostra "tentativas de manipulação
  bloqueadas nas últimas 24 h" para quem edita os agentes (decisão 0024). O aviso volta a cada
  tentativa nova.
- O simulador passa pela mesma proteção.
- O motivo "Tentativa de manipulação" (`security`) é só do atendimento automático: a equipe não o
  escolhe num transbordo manual.

## Consequências

- Mudou o texto de todos os moldes que falam com o cliente: `prompts.lock` atualizado.
- Um bloqueio indevido custa uma conversa na fila, não uma resposta errada.
- Tentativas que a regra não conhece seguem para o modelo, que já recebe o texto só como mensagem do
  cliente e passa pela revisão.

## Quando rever

- Documentos da base com instruções escondidas (PDF, planilha): próxima etapa.
- Se aparecerem tentativas que a regra não pega no registro, entra um classificador por modelo
  barato antes do roteador, com custo medido.
