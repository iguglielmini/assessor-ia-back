# 0013. WhatsApp pelo Sandbox do Twilio: webhook assinado, resposta em segundo plano, túnel em desenvolvimento

- Estado: Aceita
- Data: 2026-12-02

## Contexto

O Twilio só entrega mensagens de WhatsApp por webhook: ele chama um endereço HTTPS público a cada
mensagem e espera a resposta por no máximo 15 s. O atendimento (recepção, assistentes, junta e
revisão) pode levar até ~30 s. A API roda no computador de quem desenvolve, sem endereço público.

## Decisão

Aprovado pelo responsável do produto na fatia 4:

- **Webhook por empresa** em `POST /webhooks/twilio/whatsapp/{chave}`. A chave é aleatória (não é o id
  da empresa) e se mantém quando a mesma conta do Twilio é salva de novo, para a URL colada no
  Sandbox continuar valendo.
- **Assinatura obrigatória.** `X-Twilio-Signature` é conferida com o Auth Token da empresa sobre a URL
  pública (`PUBLIC_API_URL` + caminho, não a URL que chegou depois do túnel) e os parâmetros. Sem
  assinatura válida: 403 e evento `invalid_signature`.
- **Responder na hora, atender depois.** O webhook confere, ignora reenvios (pelo `MessageSid`, guardado
  7 dias em `channel_inbound_ids`) e responde TwiML vazio. O atendimento roda em segundo plano
  (`BackgroundTasks`) e as respostas saem pela API REST de mensagens. Mensagens do mesmo número são
  atendidas em ordem (trava em memória).
- **Verificação.** As credenciais são conferidas no Twilio antes de salvar (cifradas). O canal fica em
  `setup` e já responde; "Verificar" passa para `connected` quando a primeira mensagem chegou. O `join`
  não chega ao webhook (o Twilio consome), então a tela pede um "oi" depois dele.
- **Aviso de entrega.** Com `PUBLIC_API_URL` em https, cada envio pede ao Twilio o `StatusCallback`
  (`/webhooks/twilio/status/{chave}`, também assinado). Só `failed`/`undelivered` viram evento, com o
  motivo traduzido (por exemplo, 63016: passou de 24 horas).
- **Túnel em desenvolvimento:** cloudflared sem conta (`make tunnel`, `make tunnel-url`). A URL muda a
  cada vez que o túnel abre: atualizar `PUBLIC_API_URL` e a URL no Twilio.
- **Número do cliente** como o WhatsApp entrega (`+558391177678`, às vezes sem o 9 dos celulares
  brasileiros): o mesmo cliente chega sempre do mesmo jeito e a resposta precisa voltar para esse
  endereço. Fica cifrado e com índice cego no contato, como os outros identificadores.

## Consequências

- Ganha: o Twilio nunca espera o agente (sem reenvios por tempo esgotado); pedido forjado não entra;
  reenvio do Twilio não gera resposta duplicada.
- Perde: o atendimento em segundo plano roda no processo da API. Se a API cair no meio, aquela
  mensagem fica sem resposta (o Twilio já recebeu 200). E a trava por número só vale com uma instância.
- Em desenvolvimento, cada novo túnel pede atualizar duas configurações.
- `uncertain_delivery` (sem confirmação depois de um tempo) ficou de fora: só falhas confirmadas pelo
  Twilio aparecem.

## Quando rever

Com mais de uma instância da API ou volume maior: levar o atendimento para uma fila com worker (a
mesma que os documentos usariam) e a trava por número para o banco ou Redis. Para produção, trocar
o Sandbox por um número próprio aprovado pela Meta (mensagens iniciadas pela empresa exigem
templates) e o túnel por um domínio fixo.
