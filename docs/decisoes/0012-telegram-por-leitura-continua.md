# 0012. Telegram lido por `getUpdates` dentro da API, não por webhook

- Estado: Aceita
- Data: 2026-12-02

## Contexto

O Telegram entrega as mensagens de um bot de dois jeitos: **webhook** (ele chama um endereço HTTPS
público nosso a cada mensagem) ou **`getUpdates`** (nós perguntamos, com espera longa, se chegou algo).
Hoje a API roda no computador de quem desenvolve e no Docker local, sem endereço público. Webhook
exigiria um túnel (ngrok, cloudflared) só para testar o Telegram.

## Decisão

Aprovado pelo responsável do produto na fatia 4:

- A API lê cada bot conectado com `getUpdates` (espera de 25 s), em segundo plano, numa tarefa asyncio
  por empresa (`TelegramPolling`). Um supervisor confere a cada 5 s quem está conectado.
- Conectar apaga qualquer webhook do bot (os dois modos não convivem).
- `update_offset` fica gravado na conexão: cada mensagem é lida uma vez, mesmo depois de reiniciar.
- Mensagens de clientes diferentes são atendidas em paralelo; as do mesmo cliente, em ordem.

## Consequências

- Ganha: o Telegram funciona no computador e no Docker sem nada público; não há assinatura de webhook
  para validar.
- Perde: só **uma** instância da API pode ler cada bot (o Telegram recusa dois `getUpdates` no mesmo
  bot). Com mais de uma instância, as outras recebem 409 e ficam tentando.
- A leitura depende da API estar de pé; mensagens enviadas com a API fora ficam no Telegram até 24 h e
  são lidas quando ela volta.

## Quando rever

Ao publicar com mais de uma instância ou com um endereço HTTPS fixo: trocar para webhook com
`secret_token` (o campo `webhookRegistered` do contrato já existe) e desligar `TELEGRAM_POLLING`.
O WhatsApp pelo Twilio não tem essa escolha: é só webhook, então vai precisar do túnel em
desenvolvimento.
