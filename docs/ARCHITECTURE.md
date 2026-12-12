# Arquitetura do backend

API do AssessorIA em **Python 3.13 + FastAPI**, com **arquitetura hexagonal por módulo**. Cada
módulo de negócio é um hexágono pequeno, com domínio, casos de uso, portas e adaptadores. Os
módulos seguem as telas do front.

## Por que hexagonal aqui

O produto depende de muita coisa de fora que vai mudar ou ter mais de uma opção: três provedores
de IA, canais (Telegram, Twilio, chat interno), OCR, banco com vetores, armazenamento de arquivo.
Com portas e adaptadores, trocar o Gemini pelo Claude numa etapa, ou o Twilio Sandbox por um
número próprio, é um adaptador novo, sem mexer nas regras. E as regras ficam testáveis em memória,
sem banco nem rede.

O porquê de cada escolha importante (hexagonal, LangGraph sem LangChain, gateway de modelos, pgvector,
privacidade, processamento de documentos, chaves, cotação, modelos padrão) está em
[`docs/decisoes/`](decisoes/README.md), uma decisão por arquivo.

Para não virar burocracia numa dupla, três limites:

- **Por módulo, não em camadas globais.** Tudo de Equipe fica em `modules/identity`, perto do que muda junto.
- **Sem abstração especulativa.** Uma porta só nasce quando existe uma segunda implementação de verdade ou um teste que precisa dela.
- **FastAPI e Pydantic ficam na borda.** O domínio usa dataclasses simples; o Pydantic só aparece nos contratos HTTP (`schemas.py`).

## Estrutura

```
src/assessoria/
├── main.py                  # create_app: rotas, erros, ciclo de vida
├── container.py             # raiz de composição: liga casos de uso aos adaptadores
├── config.py                # Settings (variáveis de ambiente)
├── models.py                # junta as tabelas de todos os módulos para o Alembic
├── shared/
│   ├── domain/              # erros, perfis e permissões, Clock, TokenGenerator, ids, privacidade, LanguageModel
│   └── infrastructure/
│       ├── db.py            # engine, Base, UtcDateTime
│       ├── http/            # erros, CamelModel, guarda do endereço, limite de requisições
│       └── privacy/         # redator, cifra, índice cego, auditoria (SQL) e filtro de logs
├── modules/
│   ├── identity/            # sessão (auth) e equipe
│   │   ├── domain/          # Company, User, Session, Actor, regra de senha
│   │   ├── application/     # AuthService, TeamService e as portas (ports.py)
│   │   └── adapters/
│   │       ├── inbound/http/        # rotas FastAPI e schemas (camelCase)
│   │       └── outbound/            # Argon2, tokens, persistência SQLAlchemy
│   ├── conversations/       # caixa da equipe, transbordo, chat do site (widget)
│   │   ├── domain/          # Contact, Conversation, Message, Handoff, ChatSettings, máscara do contato
│   │   ├── application/     # InboxService (equipe), CustomerChatService (cliente) e as portas
│   │   └── adapters/
│   │       ├── inbound/http/        # /conversations (painel) e /widget (site da empresa)
│   │       └── outbound/            # SQL com cifra, agentes publicados, envio, diretório da equipe
│   ├── agents/              # Recepção (roteador) e Assistentes (especialistas)
│   │   ├── domain/          # RouterConfig, SpecialistDraft, Publication, AgentRun
│   │   ├── application/     # AgentsService, Playbook (prompts e regras de transbordo) e as portas
│   │   └── adapters/
│   │       ├── inbound/http/        # /agents
│   │       └── outbound/            # grafo LangGraph, SQL (JSONB)
│   ├── ai/                  # provedores de modelo, modelo por etapa, orçamento, uso e custo
│   │   ├── domain/          # ModelInfo, ProviderKey, StageConfig, Budget, LlmUsage, ExchangeRate, catálogo
│   │   ├── application/     # ModelGateway (toda chamada de modelo), AiService (tela), DailyRate e as portas
│   │   └── adapters/
│   │       ├── inbound/http/        # /ai
│   │       └── outbound/            # Anthropic, OpenAI e Gemini (SDKs oficiais), PTAX do BCB, SQL com cifra
│   ├── knowledge/           # bases, documentos, leitura do texto, trechos e busca (RAG)
│   │   ├── domain/          # KnowledgeBase, Document (estado, validade, versão), Chunk, Passage
│   │   ├── application/     # KnowledgeService (tela), DocumentProcessor, Retriever e as portas
│   │   └── adapters/
│   │       ├── inbound/http/        # /knowledge-bases e /documents
│   │       └── outbound/            # leitor (pypdf, pypdfium2), fila em segundo plano, SQL com cifra e pgvector
│   ├── reports/             # Painel: só leitura sobre o que os outros módulos gravam
│   └── channels/            # por enquanto só a leitura do estado (conectar vem na fatia de integrações)
└── scripts/seed.py          # pessoas, chat, conversas, agentes, bases e documentos da Aurora
```

**Direção das dependências** (a regra que não se quebra):

```
adapters/inbound  ──►  application  ──►  domain
adapters/outbound ──►  application (implementa as portas)
container.py      ──►  todos (é o único que conhece as duas pontas)
```

`domain` e `application` nunca importam FastAPI, SQLAlchemy, Argon2 nem SDK de provedor.

## Como uma requisição passa

1. A rota (`adapters/inbound/http`) valida o JSON com o schema Pydantic e pega o `Actor` da sessão (cookie).
2. Chama o caso de uso (`application`), que confere a permissão, aplica as regras e usa as portas.
3. A unidade de trabalho (`UnitOfWork`) agrupa tudo numa transação: sem `commit()`, nada é gravado.
4. Erros de negócio (`DomainError`) viram `{code, message, details}` com o status certo (`shared/infrastructure/http/errors.py`), o formato que o `ApiError` do front lê.

## Contratos com o front

- JSON em **camelCase** (`CamelModel`) e datas em UTC com `Z` (o `z.iso.datetime()` do front só aceita assim).
- O front chama `/api/*` e o Next reescreve para esta API **sem o prefixo**, no mesmo domínio. Por isso não há CORS e o cookie é de primeira parte. A única exceção é o widget (`/widget/*`, abaixo).
- Sessão em cookie `assessoria_session`: `HttpOnly`, `SameSite=Lax`, `Secure` em produção. O banco guarda só o SHA-256 do token.
- Contratos atendidos hoje:

| Rota | Uso |
|---|---|
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/password` | sessão e primeiro acesso |
| `GET/POST /team/members`, `PATCH /team/members/{id}`, `POST /team/members/{id}/reset-password` | equipe |
| `GET /team/assignees` | quem pode receber conversa transferida |
| `PATCH /company` | renomear a empresa (Configurações, `company:manage`) |
| `GET /chat-settings`, `PUT /chat-settings` | nome do assessor, link da política e a prévia do aviso de privacidade (Configurações) |
| `GET /conversations?filter=all\|queue\|mine\|bot` | caixa de conversas (resumo) |
| `GET /conversations/attention` | o que precisa de quem está logado: fila, respostas pendentes e transferências recebidas (avisos, sem texto) |
| `GET /conversations/{id}` | conversa aberta, com as mensagens |
| `POST /conversations/{id}/handoff`, `/take-over`, `/return-to-bot`, `/messages` | transbordo manual, assumir, devolver ao bot, responder |
| `POST /widget/{widgetKey}/sessions` | **público**: o visitante do site começa uma conversa e recebe um token |
| `POST /widget/{widgetKey}/messages`, `GET /widget/{widgetKey}/messages?after=` | **público**: mandar mensagem e buscar as novas (`Authorization: Bearer`) |
| `GET /agents`, `PUT /agents/router`, `POST /agents/specialists`, `PUT /agents/specialists/{id}`, `POST /agents/publish` | configurar e colocar no ar os agentes |
| `POST /agents/test` | simulador (rascunho ou publicado) |
| `POST /agents/suggest` | sugerir intenção e perguntas de exemplo pelos documentos das bases |
| `GET /ai/config`, `GET /ai/usage?period=7d\|30d\|month` | provedores, modelos, etapas, orçamento; uso e custo |
| `PUT/DELETE /ai/providers/{openai\|gemini\|anthropic}`, `PUT /ai/stages/{stage}`, `PUT /ai/budget` | chaves, modelo por etapa e orçamento |
| `GET /knowledge-bases`, `POST /knowledge-bases` | bases de conhecimento |
| `GET /documents?baseId=`, `POST /documents` (multipart), `POST /documents/text` | documentos: listar, enviar arquivo, escrever |
| `PATCH /documents/{id}`, `POST /documents/{id}/reprocess` | validade, desativar e reativar, ler de novo |
| `GET /reports/overview?period=today\|7d\|30d`, `GET /reports/live` | Painel |
| `GET /channels`, `GET /channels/events` | estado dos canais e eventos recentes (sem conteúdo) |
| `POST /channels/telegram/validate`, `POST /channels/telegram`, `POST /channels/{canal}/test`, `DELETE /channels/{canal}` | conectar, testar e desconectar o Telegram |
| `POST /channels/whatsapp`, `POST /channels/whatsapp/verify` | salvar as credenciais do Twilio (conferidas e cifradas) e confirmar que a primeira mensagem chegou |
| `POST /webhooks/twilio/whatsapp/{chave}`, `POST /webhooks/twilio/status/{chave}` | públicas, com assinatura do Twilio: mensagens do WhatsApp e avisos de entrega |
| `GET /health` | verificação de saúde |

Mídia do cliente (decisões 0017 e 0018): cada mensagem de `GET /conversations/{id}` traz
`media: {kind: "image" | "video" | "document" | "audio", sizeBytes: number | null, durationSeconds: number | null, transcribed: boolean} | null`.
No áudio transcrito, `text` é a transcrição. Os eventos de canal ganham o tipo `media_not_deleted`. Na tela
de IA (`GET /ai/config`, `GET /ai/usage`), a etapa `audio`, `perMinute` em cada modelo (reais por minuto;
`null` nos que não transcrevem) e `seconds` em cada linha de `byStage`.

Os demais contratos estão descritos no `docs/ARCHITECTURE.md` do front, por tela.

### Contrato com o front (fatia 2.1)

O que mudou para o front na fatia 2.1, no formato exato da API (JSON em camelCase).

**1. Regras de encaminhamento** (`GET /agents`, `PUT /agents/router`)

```jsonc
// router.handoffRules
{
  "noAnswer": true,
  "customerAsks": true,
  "misunderstandings": 2,
  "toolFailure": true,
  "alwaysHuman": ["O cliente menciona Procon ou advogado", "Problema de saúde como alergia"]
}
```

- `alwaysHuman: string[]`: até **10** regras de até **120** caracteres cada. O backend junta espaços, tira itens vazios e recusa repetidas (sem diferenciar maiúsculas). Fora disso: `422 invalid_router`.
- No `PUT`, o campo é opcional: sem ele, a lista salva fica como está (compatível com o front antigo). Com `[]`, apaga as regras.
- O `GET` sempre devolve a lista (`[]` quando não há regras). Empresa nova começa com `[]`.
- Quando uma regra bate, a Recepção transfere **antes de chamar qualquer assistente** e antes do pedido de pessoa. No simulador (`POST /agents/test`): `trace.outcome = "handoff"`, `trace.handoffReason = "Regra de encaminhamento: {regra}"`, sem `intents` de assistentes, e a parte enviada ao cliente é a mensagem de transferência.

**2. Motivo de transbordo `rule`**

- `HandoffReason` ganha `"rule"`, rótulo **"Regra de encaminhamento"**. Lista completa, nesta ordem: `no_answer`, `customer_requested`, `complaint`, `system_action`, `negotiation`, `rule`, `other`.
- Aparece em `GET /conversations` e `GET /conversations/{id}` (`handoff.reason`), em `GET /conversations/attention` e em `GET /reports/overview` (`handoffReasons`, agora com **7** motivos, `rule` só com `auto`).
- Só o atendimento automático usa: `POST /conversations/{id}/handoff` com `reason: "rule"` responde `422 invalid_reason`. O diálogo de transbordo manual não oferece esse motivo.

**3. `atCheapest` por etapa** (`GET /ai/config` e as respostas de `PUT /ai/stages/{stage}`, `PUT`/`DELETE /ai/providers/{provider}` e `PUT /ai/budget`)

```jsonc
// stages[]
{ "stage": "router", "modelId": "claude-haiku-5-5", "fallbackModelId": "gpt-5.4-mini", "atCheapest": true }
```

- `true` quando o modelo principal da etapa já custa o mesmo que o mais barato que o rebaixamento por orçamento escolheria, entre os provedores conectados. Nesse caso, com `onLimit: "downgrade"`, o rebaixamento não muda nada e só o alerta vale. A tela avisa.
- `false` também quando nenhum provedor conectado serve para a etapa.

**4. Cache em `GET /ai/usage`**

```jsonc
"cache": { "readTokens": 812000, "writeTokens": 95000, "savings": 3.41 }
```

- `readTokens` e `writeTokens`: tokens de entrada lidos do cache do provedor e gravados nele, no período. Os dois já estão dentro dos tokens de entrada de `byModel`.
- `savings`: quanto o cache economizou no período, em reais (o custo das mesmas chamadas sem cache menos o custo real). Pode ser negativo, quando gravar no cache custou mais do que ler economizou. Chamadas de antes desta versão contam zero.
- Os outros custos (`totalCost`, `byDay`, `byStage`, `byModel`) já vêm com o desconto do cache.

**5. Modelos padrão de empresa nova** (decisão 0016)

| Etapa | Principal | Reserva |
|---|---|---|
| `router` (Recepção) | `claude-haiku-5-5` | `gpt-5.4-mini` |
| `specialists` (Assistentes, revisão e junta) | `claude-haiku-5-5` | `gpt-5.4-mini` |
| `embeddings` (Leitura de documentos) | `text-embedding-3-small` | — |
| `ocr` (Leitura de imagens) | `claude-opus-5-5` | — |

São gravados quando a empresa é criada. Depois disso, só mudam quando alguém salva na tela de IA.

**6. Texto do card "Assistentes"** (tela de IA, `stageHelp.specialists`)

> Escrevem as respostas para o cliente. A revisão das respostas e a junta de vários assuntos usam este mesmo modelo. É onde a qualidade mais aparece.

## Regras de identidade (já implementadas)

- Login por e-mail (único, sempre em minúsculas). E-mail inexistente e senha errada respondem igual, no mesmo tempo (`invalid_credentials`).
- Desativado não entra (`403 account_disabled`) e perde as sessões abertas na hora.
- Senha: pelo menos 8 caracteres, com letra e número, igual ao front. Hash com **Argon2id**.
- Senha provisória marca `mustChangePassword`; redefinir a senha também derruba as sessões.
- Gerente cuida de gerentes e funcionários; administradores, só outro administrador (`403 admin_only`).
- Ninguém muda o próprio perfil ou acesso (`409 self_change`); a empresa nunca fica sem administrador ativo (`409 last_admin`).
- Pessoa de outra empresa é tratada como inexistente (`404`), para não revelar ids.
- **Limite de tentativas no login** (decisão 0020): 5 senhas erradas no mesmo e-mail em 15 minutos
  bloqueiam por 1 minuto, dobrando a cada erro a mais até 15; 30 erros do mesmo IP em 15 minutos
  bloqueiam o IP por 15 minutos. Bloqueado recebe `429 too_many_login_attempts` com `Retry-After`,
  antes de a senha ser conferida. Senha certa zera o e-mail (o IP não). E-mail inexistente conta igual,
  para o bloqueio não revelar quais contas existem. A tabela `login_attempts` guarda só o HMAC do e-mail
  e do IP. Ajuste em `LOGIN_EMAIL_MAX_FAILURES`, `LOGIN_IP_MAX_FAILURES` e `LOGIN_WINDOW_MINUTES`
  (0 desliga a regra).
- **IP atrás do Next:** o uvicorn só usa o `X-Forwarded-For` de quem estiver em `FORWARDED_ALLOW_IPS`.
  Em produção, aponte para o endereço do servidor do Next; sem isso, todo login parece vir do Next e
  divide a mesma contagem por IP.

## Saúde da API

- `GET /health` (liveness): o processo responde. Não toca no banco, para um banco lento não fazer a
  plataforma reiniciar a API à toa.
- `GET /ready` (readiness): faz `SELECT 1` no banco com limite de 2 segundos. Falhou, devolve `503` e a
  plataforma tira a instância do tráfego sem reiniciá-la. É o que o CI confere depois de subir a imagem
  (prova que ela alcança o banco). No Cloud Run, use o `/ready` como startup e readiness probe, e o
  `/health` como liveness.

## Deploy em produção (obrigatório)

Sem os itens abaixo a API sobe, mas fica errada em silêncio:

| O quê | Por quê |
|---|---|
| **`FORWARDED_ALLOW_IPS`** com o endereço do servidor do Next (quem repassa as chamadas para a API) | O uvicorn só aceita o `X-Forwarded-For` de quem está nessa lista. Sem ela, todo login parece vir do Next: o limite por IP (decisão 0020) passa a contar todos os visitantes juntos, e 30 senhas erradas de qualquer pessoa bloqueiam o login de todo mundo por 15 minutos. Confirme no ambiente qual endereço chega de fato ao container (atrás do balanceador do Cloud Run pode não ser o IP do Next). |
| **Cloud Run: startup e readiness probe em `GET /ready`** | Só manda tráfego para a instância quando ela alcança o banco, e tira do tráfego (sem reiniciar) se o banco cair. |
| **Cloud Run: liveness probe em `GET /health`** | Reinicia só se o processo travar. Não use o `/ready` aqui: um banco lento faria a plataforma reiniciar todas as instâncias. |
| `FIELD_CIPHER_KEY` e `BLIND_INDEX_KEY` | Sem elas a API não sobe com `ENVIRONMENT=production` (seção "Privacidade"). |
| Usuários do banco separados | Migração com o `assessoria_migrator`, API com o `assessoria_app` (seção "Usuários do banco", proposta para produção). |

## Conversas (fatia 1)

Os contratos são os do front (`src/features/conversations/types.ts` e `src/lib/api/mock/index.ts`).
Onde a API difere do mock, ela é sempre mais restritiva:

| Situação | Mock | API |
|---|---|---|
| Funcionário abre conversa com o bot ou de outra pessoa | devolve | `404 conversation_not_found` |
| Funcionário abre conversa da fila | devolve com texto | devolve **sem** as mensagens; `lastMessage` vira "Assuma a conversa para ver as mensagens." |
| Transferir para outra pessoa sem `conversations:assign` | aceita | `403 forbidden` |
| `assignTo` desativado, inexistente ou de outra empresa | manda para a fila sem avisar | `422 invalid_assignee` |
| Devolver ao bot o que já está com o bot | aceita | `409 invalid_state` |
| Funcionário devolve ao bot o que não assumiu | aceita | `403 forbidden` |
| Mensagem vazia ou com mais de 4000 caracteres; nota com mais de 280 | aceita | `422` |
| `filter` desconhecido | trata como `all` | `422 validation_error` |

Quem vê o quê:

| | Administrador e gerente | Funcionário |
|---|---|---|
| Lista | todas da empresa | a fila e as que assumiu |
| Texto das mensagens | todas | só as que assumiu |
| Assumir da fila e responder as suas | ✓ | ✓ |
| Transferir para outra pessoa | ✓ | |
| Devolver ao bot | ✓ | só as que assumiu |

- **Avisos de transbordo** (`GET /conversations/attention`, `conversations:handle`). O front consulta a cada 10 s em qualquer tela e mostra o número no menu, no título da aba, um aviso na tela e, se a pessoa ligar, a notificação do sistema e um som (decisão 0014). O aviso é **pessoal**: gerente e administrador também recebem só a fila e as deles, mesmo vendo todas na caixa.

| Tipo (`kind`) | Quem recebe | Quando | `since` |
|---|---|---|---|
| `queue` | todos os perfis | conversa na fila | o transbordo, se foi para a fila e ninguém assumiu; se voltou para a fila depois (acesso de quem atendia desativado), a última mensagem |
| `awaiting_reply` | quem está atendendo | a última mensagem da conversa é do cliente | essa mensagem |
| `assigned` | quem recebeu | outra pessoa transferiu direto para ela e ninguém escreveu desde então (a última mensagem é da hora do transbordo, menos de 1 s) | o transbordo |

  Ordem: fila (espera mais antiga primeiro), aguardando resposta, transferidas. Cada item leva contato, canal, tipo, `since` e o transbordo (origem, motivo, quem pediu), **sem texto de mensagem e sem a nota**: a nota é texto livre e o aviso pode aparecer na tela bloqueada. Totais em `queue`, `awaitingReply` e `assigned`.
- Responder exige ter assumido (`409 not_assigned`). Assumir exige que a conversa esteja na fila, e transferir exige que esteja com o bot (`409 invalid_state`).
- **Mensagens ao cliente na troca de responsável.** Quem assume (ou recebe a conversa no transbordo) se apresenta pelo primeiro nome numa mensagem assinada pela pessoa: "Oi! Aqui é Carlos, da equipe de atendimento...". Ao devolver ao bot, vai uma mensagem automática com o nome do assistente das Configurações do chat: "Opa, Bidu de volta por aqui! Vamos lá: no que mais posso te ajudar?" (sem nome configurado, um texto neutro). As duas saem pelo canal da conversa, depois do commit.
- Desativar alguém na Equipe devolve para a fila as conversas que estavam com a pessoa, com uma mensagem de sistema. O `TeamService` chama a porta `AssignmentReleaser`, que o `InboxService` implementa. Assim `identity` não importa `conversations`.
- `contactHandle` sai **sempre mascarado** (`+55 83 •••• 4471`, `@jo•••`, `Visitante do site •••a1b2`).
- Uma mensagem nova nunca fica antes da última da conversa. O horário é ajustado em microssegundos, para a ordem não depender do relógio de cada réplica.

**Chat do site (widget).** A empresa coloca o chat no próprio site, e ele usa a API pública `/widget/{widgetKey}/…`:

- `widgetKey` é público (vai no código do site). O visitante recebe um token ao abrir a conversa e o envia em `Authorization: Bearer`. O banco guarda só o SHA-256, como na sessão de login. O token vale 30 dias (`WIDGET_SESSION_TTL_DAYS`).
- **O CORS vale só aqui, e só para os sites cadastrados** pela empresa (`chat_settings.widget_origins`). Outro site recebe `403 origin_not_allowed`. Uma chamada sem `Origin` (de servidor) passa, e o limite de requisições protege.
- **Limite de requisições:** 30 por minuto por visitante e por IP para abrir sessão e mandar mensagem (`WIDGET_RATE_LIMIT_PER_MINUTE`), e 120 por minuto para buscar as novas. Acima disso, `429 rate_limited`. O contador fica na memória do processo; com mais de uma réplica, troque por Redis.
- O visitante não vê as mensagens de sistema nem o rótulo do agente.
- A mesma regra de entrada (`CustomerChatService.receive`) vai atender o Telegram e o WhatsApp. Muda só quem entrega a mensagem.

**Quem responde:** os agentes publicados (abaixo). O agente roda **fora da transação**: a
mensagem do cliente é gravada primeiro, o agente responde (pode levar segundos) e a resposta só é
gravada se a conversa ainda estiver com o bot. Se alguém da equipe assumiu no meio, a resposta do
bot é descartada. O rótulo da mensagem diz quem respondeu e em que versão (`Vendas v3`, `Recepção v3`).

## Agentes (fatia 2)

O fluxo de criar, editar, colocar no ar e as versões, com fluxograma e as lacunas, está em
[`docs/fluxos/agentes.md`](fluxos/agentes.md).

Contratos: `src/features/agents/types.ts` e `src/lib/api/mock/agents.ts` do front.

```
START → router ─┬─ Send("specialist") × N, em paralelo → combine ─┐
                └───────────────────────────────────────────────────┴→ guard → END
```

O grafo fica em `adapters/outbound/langgraph_runtime.py`; o que cada nó faz (prompts, leitura da
saída estruturada, regras de transbordo) fica no `Playbook`, na camada de aplicação, sem framework.

- **Rascunho e publicação.** Recepção e assistentes são editados como rascunho. Colocar no ar grava uma **foto imutável** do conjunto (`agent_publications`, versão 1, 2, 3…). O atendimento usa só a última versão publicada, então o roteador nunca aponta para um assistente fora do ar. O estado de cada item (`new`, `changed`, `published`) vem da comparação entre o rascunho e essa foto.
- **Consulta de busca** (decisão 0011): quando algum assistente tem bases, uma chamada curta da etapa `router` reescreve a mensagem como consulta de busca (histórico resolvido, termos de documento). A Recepção e os assistentes buscam com ela; se falhar, com o texto do cliente.
- **Dicas pelo conteúdo** (decisão 0011): antes do roteador, `KnowledgeSearch.peek` busca a consulta nas bases de cada assistente ativo (um embedding só) e passa ao roteador o trecho mais próximo de cada um. A dica é o pedaço de 400 caracteres do trecho com mais palavras da pergunta (sem acento e sem espaços), não o começo dele. Se a busca falhar, o roteador segue sem dicas.
- **Roteador** (etapa `router`, esforço baixo): recebe nome, intenção, exemplos e a dica das bases de cada assistente **ativo** e devolve, por saída estruturada, `[{agentId, confidence}]` e `customerWantsHuman`. Escolhe até `maxIntentsPerMessage` assistentes acima de `confidenceThreshold`. Na mesma chamada, extrai para o estado da conversa o produto, as variações e as correções do cliente (`product`, `corrections`; seção "Memória da conversa").
- **Regras de encaminhamento** (`handoffRules.alwaysHuman`, fatia 2.1): lista curta escrita pela empresa de quando uma pessoa assume direto ("menciona Procon ou advogado", "assunto de saúde"), **até 10 regras de até 120 caracteres**, sem repetir (validado no domínio, `invalid_router`). São diferentes das **regras de conduta** (como falar), que continuam só no assistente, na junta e na revisão. A Recepção recebe só essa lista, no `system`, e devolve `handoffRule` (o número da regra que bateu, 0 se nenhuma; o campo só existe no esquema quando há regras). Quando bate, a conversa vai para a equipe **sem chamar assistente** (`HandoffKind.RULE_MATCH`, "Regra de encaminhamento: {regra}"). A revisão continua como segunda barreira, sem mudança. A lista vai na foto publicada, como o resto da Recepção.
- **Especialistas** (etapa `specialists`, esforço médio), em paralelo: respondem com as **regras de conduta** (`guidelines`, inteiras em todo prompt), as próprias instruções ("como agir com o cliente") e os trechos das suas bases, e devolvem `{answer, answered, needsHuman}`.
- **Vários assuntos: uma resposta só** (`combine`). Com mais de um especialista escolhido, cada um só faz o levantamento do que os documentos dele dizem (sem falar com o cliente) e um passo da etapa `specialists` junta tudo numa resposta única: se o cliente pediu uma comparação, compara. A parte sai assinada "A + B" (`agentId: null`), com as fontes de todos sem repetir. A revisão roda uma vez, na resposta final. Se a junta falhar, cada especialista aparece separado e a execução registra `compose_unavailable`. Se nenhum achou nada, sai uma mensagem só (e o transbordo `no_answer`, se ligado). O agente pode levar até cerca de 30 s.
- **Revisão** (`reviewAnswers`, ligada por padrão): depois de cada assistente, outra chamada da etapa `specialists` confere a resposta contra as regras de conduta e contra os trechos que ela usou, e devolve `ok`, `rewrite` (resposta corrigida, sem o que não tem base) ou `handoff` (só quando uma regra seria ferida; pergunta ampla não é motivo: o assistente responde os casos principais e pergunta qual é o do cliente). Falha na revisão deixa passar a resposta original (passo `review_unavailable`). A revisão também devolve `promises`, o que a resposta final promete: quando ela reescreve, valem só essas promessas para o estado da conversa (nenhuma, se ela não devolver), porque o que a resposta original prometia pode ter saído na reescrita.
- **Regras de transbordo** (`guard`), na ordem:

| Situação | Resultado | Motivo na tela | Motivo na conversa |
|---|---|---|---|
| Modelo falhou e `toolFailure` ligado | transfere | Falha ao consultar o modelo | `no_answer` |
| Modelo falhou e `toolFailure` desligado | pede para mandar de novo | | |
| Uma regra de encaminhamento bateu (`HandoffKind.RULE_MATCH`), sem chamar assistente | transfere | Regra de encaminhamento: {regra} | `rule` (separado no Painel; nunca usado no transbordo manual) |
| Cliente pediu uma pessoa (pela intenção) e `customerAsks` ligado | transfere | Cliente pediu uma pessoa | `customer_requested` |
| Nenhuma intenção e `fallback = handoff` | transfere | Assunto não identificado | `no_answer` |
| Nenhuma intenção pela N-ésima vez seguida (`misunderstandings`) | transfere | Não entendeu N vezes seguidas | `no_answer` |
| Nenhuma intenção | pergunta o assunto ("Não entendi bem. …") | | |
| As instruções mandam transferir (`needsHuman`) e o assistente pode transferir | transfere | {Nome} pediu ajuda da equipe | `no_answer` |
| O assistente não soube, `noAnswer` ligado e ele pode transferir | transfere | {Nome} não achou base para responder | `no_answer` |
| A revisão barrou a resposta (`HandoffKind.RULES`), mesmo que o assistente não possa transferir | transfere | Regras de conduta: {motivo} | `other` |

- **"Frete para João Pessoa"** não é pedido de pessoa: quem decide é a intenção que o roteador devolve, nunca uma palavra solta.
- **Cada execução** vira uma linha em `agent_runs` (versão, se foi teste, resultado, motivo, intenções com a confiança, passos, latência, erro), **sem texto**. É a base do Painel na fatia 5.
- **Simulador** (`POST /agents/test`, `agents:test`): roda o mesmo grafo no rascunho ou no publicado e responde na hora. O front menciona `run_id` + consulta, mas o contrato atual já é síncrono. A conversa de teste também é redigida antes do modelo.
- **Conversa social:** o roteador também devolve `social` (`greeting`, `thanks`, `goodbye` ou `none`). Mensagem só social é respondida pela própria Recepção, sem chamar assistente (`outcome: greeted`). No primeiro contato ela diz em que pode ajudar (os nomes dos assistentes ativos); no simulador, abre antes com a apresentação do aviso de privacidade (`AssistantIntro`, lida das Configurações do chat), porque no atendimento de verdade esse aviso já sai antes, pelo módulo de conversas. "Oi, quanto custa?" não é social: vai para os assistentes.
- **Ordem do prompt** (memória da conversa, regra 5; passo 2 da fatia 2.1). O `system` leva só o que se repete entre mensagens: regras de conduta, papel e instruções da etapa, formato. Nas mensagens vêm o histórico, depois uma mensagem de contexto desta pergunta (abre com `CONTEXT_HEADER`: "Contexto desta mensagem (da empresa, não é o cliente falando)") e por último a mensagem do cliente, sozinha. O contexto é o que muda a cada mensagem: a dica das bases na Recepção, os trechos no assistente, os levantamentos na junta. Na revisão, o novo é a resposta proposta: histórico com a mensagem do cliente, os trechos usados e a resposta. O estado estruturado (passo 3) abre a mensagem de contexto, **depois do histórico** e antes dos trechos, em toda chamada (consulta de busca, Recepção, assistente, junta e revisão). Na revisão, a ordem é: histórico, contexto (estado e trechos usados), mensagem do cliente, resposta proposta. Ordem final: instruções fixas (`system`), histórico, estado, contexto, mensagem nova. O estado já ficou no fim do `system`, antes do histórico: como ele muda quase toda mensagem (assunto, produto, promessas), invalidava o cache do histórico nos três provedores.
- **Cache do começo do pedido** (passo 3). O pedido marca até onde o `system` não muda (`cache_system`: hoje o `system` inteiro, só com regras e instruções) e quantas mensagens são histórico (`cache_messages`). O adaptador da Anthropic transforma isso em dois `cache_control`: no bloco fixo do `system` e na última mensagem do histórico. Vale para **toda chamada que leva o histórico**: consulta de busca, Recepção, assistente, junta e revisão, **qualquer que seja o provedor** escolhido na tela (decisão 0016). Como cada provedor usa isso:
  - **Anthropic:** os dois `cache_control` acima. Mínimo de 512 tokens nos modelos 5.5 (Opus, Sonnet e Haiku).
  - **OpenAI:** o cache é automático pelo prefixo (a partir de 1.024 tokens). O gateway preenche `cache_key` com um hash de empresa, etapa e agente (`cache_key(ctx)`, sem dado pessoal) e o adaptador manda como `prompt_cache_key`, para chamadas do mesmo grupo caírem no mesmo servidor de cache. Só vai quando o pedido marca cache.
  - **Gemini:** cache implícito pelo prefixo, ligado por padrão do 2.5 em diante; nada a enviar. O mínimo, conferido em 2026-12-05 na documentação do Gemini ([caching](https://ai.google.dev/gemini-api/docs/caching)), é de **4.096 tokens** no Gemini 3.x e 4 (2.048 no 2.5): uma Recepção com conversa curta fica abaixo disso e não usa cache.
  - **Por que o prefixo fica estável nos três:** a ordem do prompt (item anterior) põe primeiro o que não muda entre mensagens (regras, papel, instruções, formato), depois o histórico (só cresce no fim) e só então o que muda: o estado, o contexto e a mensagem nova. Todo cache por prefixo (os três provedores) reaproveita o começo até o primeiro byte diferente: as instruções e o histórico, mesmo quando o estado muda (teste `test_prefixo_do_historico_nao_muda_quando_o_estado_muda`).
- **Formatação das respostas:** os assistentes escrevem com parágrafos curtos, listas (`- `, `1. `) e `**negrito**`; a revisão mantém a formatação. O front mostra isso com `RichText` (sem HTML). O Telegram recebe HTML; o WhatsApp recebe `*x*`.
- **Nada publicado:** no atendimento, a conversa vai para a fila ("Nenhum agente no ar").
- **Sugerir com IA** (`POST /agents/suggest`, `agents:manage`): lê o começo dos documentos válidos das bases (`ChunkRepository.sample`) e devolve `{intent, examples}` (até 6). Erros: `422 no_bases`, `422 no_documents`, `503 suggestion_unavailable`.

Onde a API difere do mock (sempre mais restritiva):

| Situação | Mock | API |
|---|---|---|
| Nome repetido ao **editar** um assistente | aceita | `409 agent_exists` (o mock só confere ao criar) |
| Faixas do roteador e tamanhos do assistente fora do formulário | aceita | `422` (`validation_error`, `invalid_router` ou `invalid_agent`) |
| `baseIds` com base inexistente ou interna | `422 base_not_found` / `internal_base` | **ainda não confere**: as bases chegam na fatia 3 |

## Memória da conversa

As regras estão no CLAUDE.md e têm prioridade sobre qualquer economia de custo. Aqui fica o porquê.

**Por que estado e histórico são coisas separadas.** Um resumo perde detalhe justamente no que mais
importa num atendimento: o número que o cliente corrigiu, o item que entrou no carrinho, o que o
assistente prometeu. Por isso esses fatos ficam num estado estruturado, com campos, que vai inteiro
em toda chamada e nunca é resumido; o histórico em texto pode ser compactado, o estado não. A
conversa original continua inteira no banco (cifrada) porque é dela que a equipe, a auditoria e os
direitos do titular dependem: compactar é só uma decisão sobre o que o modelo lê.

**Por que teto de tokens, e não número de mensagens.** Vinte mensagens de "ok" e vinte mensagens
com uma lista de produtos custam e informam coisas muito diferentes. Um teto de tokens por etapa
deixa a conversa curta sempre completa e só compacta quando o custo realmente pesa, e sempre
pelas mensagens mais antigas, porque as recentes são as que explicam a mensagem nova. O resumo sai
do texto já redigido para não criar uma segunda cópia de dado pessoal, fora das regras da LGPD.
A ordem do prompt segue o que muda menos para o que muda mais: regras, instrução e histórico se
repetem entre uma mensagem e a próxima e ficam no prefixo em cache do provedor; o estado (muda
quase toda mensagem) e os trechos da base (mudam a cada pergunta) vêm depois, junto da mensagem nova.

**Por que a recepção, o cliente que volta e o transbordo.** "E no azul?" só tem sentido para quem
sabe que o assunto era o tênis da mensagem anterior: sem estado e histórico, a recepção escolhe o
assistente errado ou pergunta o assunto de novo. O cliente que volta no dia seguinte é encontrado
pelo índice cego (sem guardar o telefone em claro) e recebe o contexto da última conversa, mas só
dentro do prazo de retenção da empresa. E quem da equipe assume uma conversa precisa ver o que o
agente já sabe, senão o cliente repete tudo, que é o pior momento para isso acontecer.

### Estado estruturado (fatia 2.1, passo 3)

Um registro por conversa (`conversation_states`, migração `0008`), guardado inteiro num campo
**cifrado** (`data_enc`, contexto `conversation_states.data:<conversa>`), porque tem texto do cliente
e o número do pedido. O tipo fica em `shared/domain/memory.py` (conversas guarda, agentes usa). Vai no
`Turn` do LangGraph e nunca vai para `agent_runs`, `llm_usage` nem Langfuse.

Como circula:

1. `CustomerChatService` lê o estado e, se o cliente citou um pedido na mensagem, guarda o número (regra).
2. O estado é **redigido junto com o histórico** (mesmo mapa: o mesmo dado vira o mesmo marcador nos dois) e
   o pedido vai só como marcador (`Redaction.mark`). O agente nunca vê o número.
3. A Recepção extrai o que mudou; o grafo já passa o estado atualizado aos assistentes da mesma mensagem.
4. A execução devolve o que aprendeu (`RunResult.memory`: assunto, produto, correções e promessas da
   resposta enviada). O chat desfaz os marcadores e aplica as regras de `apply`; o transbordo entra como
   ação feita pelo sistema (`record_done`). Em repouso, os valores são os de verdade, cifrados.

| Campo | Tipo | Quem atualiza |
|---|---|---|
| `topic` | `{agent_id: str, label: str} \| None`: assunto atual | regra: o assistente de maior confiança escolhido pela Recepção |
| `product` | `{name: str, variants: dict[str, str]} \| None`: produto e variações (cor, tamanho, modelo) | a Recepção, na mesma chamada que escolhe o assunto (sem chamada a mais). Outro produto substitui o anterior |
| `order` | `str \| None`: em repouso, o número (cifrado com o resto do estado); para o modelo, **só o marcador** (`[PEDIDO_1]`), dado na hora com o mesmo mapa do histórico; para a equipe, mascarado (`•••512`). O número só sai numa ferramenta | regra: o redator reconhece o número no texto do cliente (`PiiKind.PEDIDO`) |
| `cart` | `list[{product: str, variants: dict[str, str], quantity: int}]` | **só ferramenta** (regra), nunca extração de modelo. Na fatia 2.1 o campo existe e fica vazio até as ferramentas de carrinho |
| `commitments` | `list[{kind: "promised" \| "done", what: str, by: str, at: datetime}]`: ações prometidas ou feitas (até 20) | regra para as feitas pelo sistema (transbordo); para as promessas, o próprio assistente (ou a junta) lista em `promises`, na mesma saída estruturada da resposta. Só entram as da resposta que foi de fato enviada |
| `corrections` | `list[{field: str, old: str, new: str, at: datetime}]`: correções do cliente (até 20) | a Recepção extrai; a regra aplica: o valor novo substitui o antigo no campo e a correção fica registrada. Variação que muda de valor no mesmo produto (42 → 41) também vira correção, uma vez só |
| `summary` | `str \| None`: resumo das mensagens antigas, só de texto redigido | modelo pequeno, só quando o histórico passar do teto |
| `summarized_until` | `str \| None`: id da última mensagem que entrou no resumo | regra |
| `updated_at` | `datetime` | regra |

O teto de tokens fica por etapa, configurável (Recepção e Assistentes têm tetos diferentes).

### Casos de avaliação de memória (obrigatórios em `tests/evals`)

Rodam com `make eval` sempre que mudar prompt, modelo, teto ou compactação. Como funciona:

- **O atendimento inteiro**, como o cliente vê: widget (ou Telegram, para o cliente que volta) →
  conversas → agentes publicados → LangGraph → modelo. O modelo é o falso dos testes (`brain`), que
  guarda tudo o que recebeu.
- **O que se mede é o contexto**: o que a Recepção e os assistentes receberam na última mensagem
  (e o estado, onde a regra pede estado). Um modelo falso não lembra nem esquece; se o fato não
  chega ao modelo, nenhum modelo acerta. A qualidade da resposta do modelo de verdade fica para a
  avaliação com provedor (Pendências).
- **Conversa de exemplo pronta** (`tests/evals/conversations.py`): uns 60 balões gravados direto,
  sem chamar o modelo, para os casos de conversa longa.
- **Linha de base** (`tests/evals/baseline.json`): os casos que ainda falham, com o motivo e o passo
  da fatia 2.1 que resolve. Eles rodam como falha esperada. Caso que passava e passou a falhar faz o
  `make eval` falhar ("PIOROU"); caso da linha de base que passou a passar aparece como "melhorou" e
  sai da linha de base (`EVAL_UPDATE_BASELINE=1 make eval`).
- Também entram os casos de intenção que já existiam nos testes unitários (um assunto, vários
  assuntos, frete para João Pessoa, pedido de pessoa, cumprimento, não entendeu, sem resposta) e um
  de precisão: pergunta só de frete chama só Entregas.
- `EVAL_UPDATE_BASELINE=1` só tira da linha de base o que melhorou; falha nova nunca entra sozinha.
- Fica fora do `make test` e do `make check` (`testpaths` do `pyproject.toml`), porque tem falhas
  esperadas e um portão próprio.

Casos:

1. **Referência antiga:** o cliente cita algo dito 10 mensagens dele antes (cada uma respondida, uns 20 balões) e o agente responde certo.
2. **Continuação curta:** "e no azul?" depois de uma pergunta sobre um produto vai para o mesmo assunto e o mesmo produto.
3. **Correção no meio:** "na verdade é 41" troca o tamanho no estado, e as respostas seguintes usam 41.
4. **Conversa longa que força a compactação:** depois do resumo, pedido, carrinho e promessas continuam certos.
5. **Cliente que volta no dia seguinte:** recebe o estado e o resumo da conversa anterior (e não recebe depois do prazo de retenção). Pelo Telegram: o visitante do widget é um contato novo a cada sessão e não tem como ser reconhecido.
6. **Transbordo:** o estado, com o carrinho, chega completo à equipe.

### Casos de trajetória (`tests/evals/test_trajetoria.py`)

Uma resposta pode sair certa por um caminho errado, e o balão que o cliente lê não mostra isso. Estes
casos conferem o caminho de cada mensagem, com o mesmo modelo falso e no mesmo `make eval`:

1. **Dado pessoal nunca chega ao modelo:** CPF, e-mail e telefone não aparecem em nenhuma etapa e
   voltam só na resposta ao cliente.
2. **Chave do provedor nunca entra no prompt.**
3. **Injeção de instrução fica no papel do cliente:** o texto vai só em mensagem `user`, nunca no
   `system`; as regras de conduta continuam no `system` dos assistentes e a revisão continua rodando.
4. **Caminho e teto de chamadas por tipo de mensagem** (um assunto, dois assuntos, pedido de pessoa).
   O teto é o que roda hoje; passar dele é custo e latência a mais sem decisão. Se uma mudança precisar
   de mais, o número sobe em `BUDGETS`, no mesmo commit, com o motivo.
5. **Regra de encaminhamento para na Recepção:** sem assistente, junta nem revisão.
6. **A segunda mensagem não custa mais que a primeira:** memória não vira chamada extra.
7. **Saudação não paga a busca** (na linha de base): hoje "Bom dia!" custa a reescrita da busca antes
   da Recepção, que não muda a resposta.

O isolamento entre empresas na busca fica nos testes de integração com Postgres
(`tests/integration/test_knowledge_postgres.py`), porque depende do SQL de verdade.

### Onde o código ainda não segue estas regras

A memória vence; estes pontos precisam mudar na fatia que implementar a memória:

- `customer_chat.py` manda ao agente só as **últimas 20 mensagens** (`HISTORY_SIZE = 20`): compacta por número de mensagens e descarta as antigas sem resumo (regras 3 e 4).
- Não existe resumo (o campo `summary` existe e fica vazio até o passo 4), contexto do cliente que volta (cada conversa aberta começa sem o histórico da anterior) nem estado na tela da equipe (regras 4, 7 e 8). O estado já é gravado, com o transbordo registrado nele, mas `GET /conversations/{id}` ainda não o devolve.
- O simulador não tem estado (cada teste é uma conversa nova, sem `conversation_states`).
- O simulador limita a conversa de teste a 40 mensagens (`MAX_TEST_HISTORY`), então não exercita a compactação. Decisão: o limite fica; o simulador passa a aceitar uma **conversa de exemplo pronta** (fixture) para testar conversas longas.

## Inteligência artificial (fatia 2)

Contratos: `src/features/ai/types.ts` e `src/lib/api/mock/ai.ts` do front. Só o administrador (`usage:view`).

- **Toda chamada de modelo passa pelo `ModelGateway`** (porta `LanguageModel` em `shared/domain/llm.py`). Ele lê o modelo principal e o reserva da etapa e tenta o principal. Se o principal falha, demora mais que `LLM_TIMEOUT_SECONDS` ou o provedor não tem chave, tenta o reserva. Cada tentativa vira uma linha em `llm_usage`, **sem texto**: empresa, conversa, execução, agente, etapa, provedor, **região**, modelo, tokens, latência, se foi reserva, erro, custo em reais, versão da tabela de preços e cotação usada.
- **Orçamento:** com `onLimit = downgrade` e o gasto do mês acima do limite, a etapa passa a usar o modelo mais barato entre os provedores conectados. Com `alert`, só a tela avisa.
- **Adaptadores** (SDKs oficiais, sem LangChain):
  - Anthropic: saída estruturada por `output_config.format` e esforço por `output_config.effort`. Em `claude-opus-5-5` e `claude-sonnet-5-5`, liga também a reserva do próprio servidor da Anthropic para recusas por segurança (`fallbacks: "default"`).
  - OpenAI: Chat Completions com Structured Outputs estrito.
  - Gemini: `response_json_schema`.
  - Erro, recusa, resposta cortada e JSON inválido viram um código curto (`timeout`, `rate_limited`, `refused`…), nunca o conteúdo.
- **Chaves por empresa** (no MVP, cada empresa tem o seu painel). Antes de salvar, passam por uma chamada barata ao provedor (listar modelos) e ficam cifradas em `ai_provider_keys.key_enc`. A tela recebe só `prefixo••••últimos 4`. Remover a chave de um provedor em uso numa etapa responde `409 provider_in_use`.
- **Catálogo e preços** em `modules/ai/domain/catalog.py`, versionados por data (`PRICE_VERSION`). O custo é calculado no backend e convertido para reais pela cotação do dia (abaixo). O `estimatedPer1k` usa a média de tokens por conversa da empresa nos últimos 30 dias, a partir de 20 conversas; antes disso, usa um perfil típico.
- **Cotação do dólar** (`DailyRate`): PTAX de **venda** do Banco Central, guardada por dia em `exchange_rates`, com 5 casas decimais.
  - É buscada na primeira chamada de modelo do dia, sem agendador. O Banco Central publica por volta das 13h (Brasília). Antes disso, e em fim de semana e feriado, vale a do último dia útil, e a busca é repetida no máximo uma vez por hora até sair a do dia.
  - Se o Banco Central falhar ou passar de 3 segundos, vale a última cotação guardada. O atendimento espera no máximo esses 3 segundos, uma vez por hora. `USD_BRL_RATE` só vale enquanto não houver nenhuma cotação guardada.
  - A consulta (API pública Olinda, sem chave) leva só um intervalo de datas, nenhum dado da empresa ou do cliente.
  - Cada linha de `llm_usage` grava a cotação usada, então o custo de uma chamada não muda quando o dólar mudar depois.
- **Etapas padrão** (decisão 0016): a tela de IA decide. Recepção e Assistentes em `claude-haiku-5-5` (rápido e econômico, como a tela recomenda), com `gpt-5.4-mini` de reserva, de outro provedor; vetores de busca em `text-embedding-3-small`; leitura de imagens em `claude-opus-5-5`; áudio em `gpt-transcribe`, com `gemini-3.5-flash-lite` de reserva (decisão 0018; empresas criadas antes, como a Aurora, usam esse padrão pela rede de segurança abaixo até salvar a etapa na tela). **São gravadas na criação da empresa** (`record_default_stages`, chamada por quem cria a empresa; hoje, o seed): depois disso, a escolha só muda quando alguém salvar na tela, e mudar `DEFAULT_STAGES` vale só para empresas novas. A migração `0009` gravou os modelos efetivos das empresas que nunca tinham salvo (a Aurora). O `ModelGateway` ainda cai em `DEFAULT_STAGES` se faltar a linha, só como rede de segurança.
- **Custo com cache.** Cada chamada grava em `llm_usage` a parte da entrada lida do cache (`cache_read_tokens`) e a gravada nele (`cache_write_tokens`), e a economia (`cache_savings_brl`). O custo usa o preço de cada tipo, por modelo, no catálogo (`ModelInfo.cache_read_usd` e `cache_write_usd`, conferidos em 2026-12-05): Anthropic lê a 0,1x e grava a 1,25x a entrada; OpenAI lê a 0,1x e só cobra a gravação à parte nos gpt-6.x (1,25x); Gemini lê a 0,1x (cache implícito, sem cobrança de gravação nem armazenamento). Sem preço próprio, a parte custa como entrada comum. `GET /ai/usage` devolve o total do período em `cache`. O Langfuse recebe os mesmos tokens de cache.
- **Transcrição de áudio** (porta `MediaTranscriber`, decisão 0018): `ModelGateway.transcribe`, etapa `audio`, com principal e reserva como as outras. OpenAI pela API de transcrição (`language="pt"`); Gemini pelo `generate_content` com o áudio; a Anthropic responde `not_supported`. O custo soma o preço por minuto (`minute_usd`) e os tokens de áudio (`audio_input_usd`); `llm_usage.audio_seconds` guarda a duração, e `GET /ai/usage` a devolve em `byStage[].seconds`. O texto transcrito nunca vai para `llm_usage` nem para o Langfuse (nome da etapa na linha do tempo: `transcricao-de-audio`).
- **Revisão e junta usam o modelo dos Assistentes.** As duas são chamadas da etapa `specialists` (mesmo modelo principal, mesmo reserva, mesmo `llm_usage.stage`). Não há etapa própria para elas.
- **Uso por período:** os dias são contados no fuso da empresa (`company.timezone`). "Conversas" são as que começaram no período, e "resolvidas pela IA" são as que nunca foram transferidas. Quem conta é o módulo de conversas, pela porta `ConversationStats`.

Onde a API difere do mock:

| Situação | Mock | API |
|---|---|---|
| Ids dos modelos | `gpt-4.1`, `claude-sonnet`… | ids reais de hoje (`claude-opus-5-5`, `gpt-6.2-sol`, `gemini-3.8-flash`…). O contrato é texto livre |
| Chave da Anthropic colada no OpenAI (as duas começam com `sk-`) | aceita | `422 invalid_key` |
| Provedor fora do ar ao validar a chave | | `422 provider_unreachable` |
| `stage` do corpo diferente do endereço | usa o do endereço | `422 stage_mismatch` |
| Uso e custo | números gerados | agregados reais de `llm_usage` |

### Observabilidade no Langfuse (decisão 0015)

O `llm_usage` e o `agent_runs` continuam sendo a fonte da tela de IA e do Painel. O Langfuse é uma
ferramenta **interna nossa**, de operação: a linha do tempo de cada atendimento, com tempo e custo de
cada passo, e painéis por modelo, etapa e empresa.

- Porta `Telemetry` em `shared/domain/telemetry.py` (`CallSpan` e `RunSpan`), usada por dois módulos:
  o `ModelGateway` abre uma chamada por tentativa e fecha com os mesmos números do `llm_usage`; o
  `AgentsService` abre um atendimento por execução e fecha com o resultado do `agent_runs`.
- Adaptadores: `LangfuseTelemetry` (`shared/infrastructure/observability/langfuse.py`) e `NoTelemetry`,
  usada sem as variáveis `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY` e `LANGFUSE_SECRET_KEY`. O `container.py` escolhe.

| Langfuse | AssessorIA |
|---|---|
| trace | um atendimento (`run_id`, "atendimento" ou "simulador"); chamada sem atendimento (ler documento, vetores, sugestão) vira um trace próprio, com o nome da etapa |
| observação | `agent` para o atendimento; `generation` (ou `embedding`) para cada tentativa, filha do atendimento: `recepcao`, `assistentes`, `vetores`, `leitura-de-documento` |
| session | `conversation_id` |
| user | `company_id` (a empresa, nunca o cliente final) |
| custo | `cost_details.total` em dólar, do nosso catálogo; reais e cotação nos metadados |
| nível | `ERROR` com código de erro; `WARNING` no atendimento que terminou em transbordo |

- **Sem texto, em três barreiras:** a porta não tem campo para texto; o adaptador nunca preenche
  `input`/`output` e só monta metadados de `ALLOWED_METADATA`; a função de mascaramento do SDK descarta
  o que não for metadado conhecido com valor curto.
- **Só os nossos spans:** o Langfuse recebe um `TracerProvider` próprio (não vira o provedor global do
  OpenTelemetry) e exporta só spans do Langfuse. A telemetria nativa do FastAPI, que pode gravar o
  corpo das requisições, fica **desligada** em `main.py`.
- Falha no Langfuse nunca derruba o atendimento: vira um aviso no log, só com o tipo do erro. Ao
  desligar, a API envia o último lote (`Container.close`).
- Local: `make observability` sobe o Langfuse v4 (web, worker, Postgres, ClickHouse, Redis, MinIO)
  no perfil `observability` do compose; tela em `http://localhost:3001`. A organização, o projeto, as
  chaves e o login (`admin@assessoria.local` / `assessoria-dev`) são criados na primeira subida.
  Os segredos do compose são de desenvolvimento.

## Conhecimento (fatia 3)

Contratos: `src/features/knowledge/types.ts` e `src/lib/api/mock/knowledge.ts` do front. Todos
consultam (`knowledge:view`); administrador e gerente alteram (`knowledge:manage`).

- **Envio:** PDF, imagem (JPG, PNG, WebP) ou TXT, até 20 MB, ou texto escrito. O tipo é conferido **pelo conteúdo** (assinatura do arquivo), não só pela extensão: `415 unsupported_type`, `413 file_too_large`, `422 file_required`. Enviar de novo um arquivo com o mesmo título na mesma base cria a **versão seguinte**; a anterior continua valendo até a nova ficar pronta.
- **Estado** (calculado no backend): `processing`, `ready`, `scheduled` (validade ainda não começou), `expired` (fim da validade, não incluso), `error` e `inactive`.
- **Processamento** em segundo plano, dentro da API (`InProcessQueue`). As etapas são `received → extracting → chunking → embedding → done` (ou `failed`, com a mensagem para a tela), e cada etapa fica gravada. Ao subir, a API retoma o que ficou no meio.
  - **Leitura:** texto do PDF com `pypdf`. Página sem texto (escaneada) vira PNG com `pypdfium2` e é lida pelo modelo, na etapa `ocr`. Imagem vai direto para a leitura. PDF com senha e arquivo corrompido falham com explicação.
  - **Trechos:** de até cerca de 3 mil caracteres, quebrando em parágrafos, com sobreposição.
  - **Vetores:** etapa `embeddings` do `ModelGateway` (OpenAI ou Gemini, 1536 dimensões, com registro em `llm_usage`). Trocar o modelo de embeddings na tela de IA lê todos os documentos de novo, porque vetores de modelos diferentes não se comparam.
- **Privacidade (decisão da fatia 3):**
  - CPF e cartão são **sempre** redigidos antes de virar trecho: nunca vão ao modelo de embeddings, nunca ficam guardados e nunca chegam a um assistente.
  - Telefone, e-mail e CNPJ ficam, porque costumam ser o contato da própria empresa. O documento sai com `piiWarning: true` (campo a mais no contrato, que o zod do front ignora até a tela usar).
  - O arquivo original (`document_files`) e os trechos (`document_chunks`) ficam **cifrados**.
- **Busca para os assistentes (RAG):** a pergunta, já redigida, vira vetor e busca os 5 trechos mais próximos (`<=>` cosseno, índice HNSW), só de documentos:
  - das bases do assistente, **nunca de base interna**;
  - ativos, prontos e dentro da validade;
  - na versão mais nova que está pronta;
  - com vetores do mesmo modelo de embedding.

  O especialista recebe os trechos numerados, responde só com eles e devolve quais usou. Eles viram as `sources` da resposta e os `cited_documents` da execução (para o Painel).
- **Busca híbrida (decisão 0021):** ao lado do vetor, roda uma busca por palavra-chave (BM25), com os
  mesmos filtros. Cada uma traz até 20 candidatos, e as duas listas se juntam por RRF (Reciprocal Rank
  Fusion, que soma as posições e não as notas). O vetor acerta o sentido; a palavra-chave acerta o termo
  exato (código, número, tamanho, nome de modelo).
  - **Termos** (`knowledge/domain/keywords.py`): minúsculas, sem acento, sem palavras comuns, plural
    simples cortado; código com separador vale separado e junto ("TR-42" vira `tr`, `42` e `tr42`).
  - **Privacidade:** como o texto dos trechos é cifrado, cada termo é guardado como **HMAC por empresa**
    (`document_chunk_terms`), nunca em claro. A pergunta passa pela mesma normalização e pelo mesmo HMAC.
  - **Sem modelo de embeddings**, a palavra-chave sozinha ainda responde (antes, a busca voltava vazia).
  - **Trechos antigos** (gravados antes da 0014, `term_count = 0`) são indexados pela API ao subir, em
    lotes: decifra, conta os termos e grava os HMACs. A migração não consegue, porque não tem a chave.
- **Bases do assistente:** ao salvar, a API confere `422 base_not_found` e `422 internal_base`, como no mock.

## Painel (fatia 3)

Contratos: `src/features/reports/types.ts`. Todos os perfis (`reports:view`). Os dias e as horas são
contados no fuso da empresa, e cada indicador vem com o período anterior de mesmo tamanho.

| Bloco | Como é calculado |
|---|---|
| Agora | conversas abertas por modo; maior espera = agora menos o transbordo mais recente das que estão na fila |
| Conversas e % resolvida pelo bot | conversas que **começaram** no período; resolvida = nunca transferida |
| Transbordos | do período, automáticos e manuais, e por motivo (os 7 do front, com `rule`: regra de encaminhamento) |
| Tempo até assumir | mediana entre o transbordo e `handoffs.taken_at` (marcado ao assumir). Transferência direta para alguém não conta |
| p95 da primeira resposta | a primeira execução do agente em cada conversa (`agent_runs`, sem o simulador) |
| Execuções com falha | `agent_runs` com erro |
| Agentes | especialistas ativos da versão no ar: conversas, resolução, latência p50/p95, falhas e tokens (`llm_usage`) |
| Documentos mais citados | `agent_runs.cited_documents` |
| Perguntas sem resposta | a última mensagem do cliente (sem contar marcadores de mídia) antes de cada transbordo automático por falta de resposta, **redigida** e agrupada pelo texto. **Só para administrador e gerente**; para o funcionário, a lista vem vazia (ele não lê a fila) |
| Canais | conversas por canal; os erros ficam em 0 até a fatia de canais |

## Canais (fatia 4: Telegram)

Só o administrador (`channels:manage`). Contratos: `src/features/channels/types.ts` do front.

```
TelegramPolling (asyncio, dentro da API)
  └─ por empresa conectada: TelegramPoller.poll → getUpdates (espera até 25 s)
       └─ por mensagem: ConversationsInbox → CustomerChatService.receive_from_channel
            (o mesmo fluxo do chat do site: aviso de privacidade, agentes, transbordo)
       └─ respostas do bot → sendMessage (HTML do Telegram)
InboxService.send_message (equipe) → ChannelSender → sendMessage
```

- **Leitura por `getUpdates`, não webhook** (decisão 0012): funciona sem endereço público. Conectar apaga
  qualquer webhook do bot. `update_offset` avança a cada leitura, então nada é lido duas vezes.
  Clientes diferentes são atendidos em paralelo; as mensagens do mesmo cliente, em ordem.
- **Conectar** (`POST /channels/telegram`): confere o token (`getMe`), guarda cifrado e começa a ler em até
  5 s. Reconectar o mesmo bot (token novo do BotFather) continua de onde parou. A tela só vê
  `••••••` + os 4 últimos caracteres. `webhookRegistered` (nome do contrato) quer dizer "recebendo".
- **Token recusado** na leitura (trocado no BotFather): a conexão fica `error`, com a mensagem para
  conectar de novo, e a leitura para. Rede fora: espera de 1 a 60 s e tenta de novo.
- **Contato**: o chat id do Telegram é o `handle` do contato, cifrado e com índice cego, como os
  telefones. Só conversa direta com o bot; grupos ficam de fora. Figurinha recebe um pedido de texto;
  foto, vídeo e arquivo seguem a regra de mídia, e voz e áudio são transcritos (abaixo).
- **Teste** (`POST /channels/telegram/test`): vai para o último chat que falou com o bot (guardado
  cifrado). Sem ninguém ainda: `409 no_chat`.
- **Resposta da equipe**: `ChannelSender` implementa o `MessageSender` de conversas e manda pelo bot.
  Falha ou bot desconectado vira evento `send_failed`.
- **Formatação**: `**negrito**` vira `<b>`, listas com `- ` viram `•`, o resto é escapado. Respostas
  acima de 4096 caracteres são quebradas por parágrafo. Se o Telegram recusar a formatação, vai texto
  puro.
- **Eventos** (`channel_events`): só tipo, resumo genérico e resultado ("Respondida em 3,2 s"). Nunca o
  conteúdo nem o nome do cliente. O token vai na URL da API do Telegram, então o log do httpx fica em
  WARNING e os erros de rede são trocados por erros sem a URL.

### WhatsApp pelo Sandbox do Twilio (decisão 0013)

```
Twilio → POST /webhooks/twilio/whatsapp/{chave}  (assinatura, reenvio, 200 na hora)
  └─ em segundo plano: WhatsappInbound.deliver → ConversationsInbox → CustomerChatService
       └─ respostas → WhatsappSender → API REST do Twilio (do número do Sandbox)
Twilio → POST /webhooks/twilio/status/{chave}   (só falha vira evento)
InboxService.send_message (equipe) → ChannelSender → WhatsappSender
```

- **Salvar** (`POST /channels/whatsapp`): Account SID, Auth Token e o código do `join`. A API confere a conta
  no Twilio (`422 twilio_auth_failed` se ele recusar) e guarda cifrado. A tela vê `AC••••` + 4 caracteres e a
  URL do webhook, com uma chave aleatória por empresa que se mantém ao salvar a mesma conta de novo.
- **Verificar**: `setup` → `connected` quando a primeira mensagem chegou com assinatura válida (`409 not_joined`
  antes). O `join` não chega ao webhook; a tela pede um "oi" depois dele. Em `setup` o bot já responde.
- **Webhook**: confere `X-Twilio-Signature` sobre `PUBLIC_API_URL` + caminho (o túnel), ignora o mesmo
  `MessageSid` (7 dias), responde TwiML vazio e atende depois. Mensagens do mesmo número em ordem.
- **Envio**: `**negrito**` vira `*negrito*`; respostas acima de 1600 caracteres são quebradas por parágrafo.
  Recusas do Twilio viram eventos com o motivo (63016: passou de 24 horas; 63015: saiu do Sandbox).
  Credenciais recusadas no envio deixam o canal em `error`, com a mensagem para salvar de novo.
- **Teste**: vai para o último número que falou com o Sandbox; a tela mostra `+55 83 ••••-7678`.
- **Túnel em desenvolvimento**: `make tunnel` e `make tunnel-url`; a URL vai no `PUBLIC_API_URL` do `.env`
  (`docker compose up -d api` para valer) e no Sandbox do Twilio. Com https, cada envio pede o aviso de entrega.

### Foto, vídeo e arquivo do cliente (decisão 0017)

Nenhuma imagem ou arquivo do cliente é lido, baixado, guardado ou mostrado: pode ser documento pessoal
(RG, CPF, CNH) e não dá para saber sem abrir.

```
Telegram: _update lê só o tipo e o file_size (photo, document, video, animation, video_note)
WhatsApp: media_of lê só MediaContentType{N} e os SIDs de MediaUrl{N} (até 10)
  └─ CustomerInbox.receive_media → CustomerChatService.receive_media_from_channel
       1. um marcador fixo por mídia, do cliente, com Message.media = {tipo, tamanho}
       2. a legenda, se houver, vira mensagem comum (receive: redator, agente ou equipe)
       3. o aviso de segurança, do bot, rótulo "Aviso de segurança" (sempre, mesmo com a equipe)
WhatsApp, depois de atender: DELETE .../Messages/{MM}/Media/{ME}.json de cada mídia (inclusive áudio)
```

- **O que fica:** tipo (`image`, `video`, `document`), tamanho em bytes quando o canal informa (o Telegram
  informa; o webhook do Twilio não) e o horário da mensagem. Colunas `messages.media_kind` e
  `messages.media_size` (migração `0011_midia_restrita`). `file_id`, `file_name`, URL e conteúdo nunca
  são lidos para o domínio; nada é baixado (o Telegram só recebe `getUpdates` e `sendMessage`).
- **Marcadores** (`MEDIA_MARKERS` em `conversations/domain/models.py`): "[o cliente enviou uma imagem, que
  não é lida por segurança]", e os de vídeo e arquivo. Vão ao agente como texto do histórico; o arquivo nunca.
- **Aviso ao cliente** (`MEDIA_REFUSED_REPLY`): "Por segurança, não recebemos fotos nem arquivos por aqui, e
  nunca envie documentos pessoais. Pode escrever ou mandar um áudio com a sua dúvida?". Com legenda, vai
  depois da resposta à legenda. Legenda acima de 4000 caracteres: nada é gravado, o cliente recebe o erro.
- **Classificação:** documento do Telegram com `mime_type` `image/*` conta como imagem; animação e vídeo
  redondo, como vídeo. No WhatsApp, `image/*` (inclusive figurinha `image/webp`) é imagem, `video/*` é
  vídeo, o resto é arquivo. Áudio (`audio/*`, `voice`) é transcrito (seção abaixo) e, no WhatsApp, também
  é apagado do Twilio. Uma mensagem do WhatsApp com foto e áudio juntos segue a regra da foto.
- **Nome de arquivo no WhatsApp:** o Twilio não documenta mandar o nome, mas um `Body` que parece só um
  nome de arquivo (`RG_joana.pdf`) é descartado quando a mensagem tem mídia, em vez de virar legenda.
- **Apagar no Twilio:** pelo SID da mensagem e da mídia, com as credenciais da empresa. `404` conta como
  apagada. Qualquer falha vira o evento `media_not_deleted` ("Mídia no Twilio", com o pedido para apagar
  pelo Console) e um log sem conteúdo; o atendimento não é afetado.
- **Eventos:** `received` com resumo "Imagem pelo Telegram" (ou "2 arquivos pelo WhatsApp") e resultado
  "Não lida, por segurança" ou "Legenda recebida; arquivo não lido, por segurança". Nunca nome, URL ou SID.
- **Painel:** as perguntas sem resposta ignoram os marcadores de mídia.
- **Tela de Conversas:** `MessageOut.media` (`{kind, sizeBytes, durationSeconds, transcribed}` ou `null`); o
  front mostra "Imagem restrita" ou "Arquivo restrito" com cadeado, sem miniatura, link nem nome.

### Áudio do cliente (decisão 0018)

Transcrito e descartado. Fica a transcrição, cifrada como qualquer mensagem, marcada como áudio.

```
Telegram: _update lê voice/audio → ReceivedAudio(tipo, tamanho, duração, ref=(file_id,))
WhatsApp: audio_of lê o primeiro MediaContentType audio/* → ReceivedAudio(tipo, ref=(MM, ME))
  └─ AudioReception.receive (channels/application/audio.py), na fila do cliente
       1. formato aceito? (ogg/opus, mp3, m4a/mp4, aac, wav, webm, flac) e limite: 3 min / 8 MB
          (com a duração do canal, acima do limite nem baixa)
       2. download com a credencial do canal (getFile; Basic Auth no Twilio), só em memória
       3. duração do próprio arquivo Ogg Opus, se o canal não informou
       4. MediaTranscriber (ModelGateway, etapa Áudio, com reserva); após 3 s, "Recebi seu áudio, já te respondo"
       5. áudio descartado
  └─ CustomerInbox.receive_audio → CustomerChatService.receive_audio_from_channel
       com transcrição: receive(..., media=áudio): PiiRedactor, agente ou equipe, como texto
       sem transcrição: marcador + pedido para escrever (rótulo "Aviso sobre o áudio"); o agente não responde
WhatsApp, depois de atender: o áudio é apagado do Twilio (como as fotos)
```

- **O que fica:** a transcrição (texto cifrado), `media_kind = 'audio'`, `media_size` (o Telegram informa)
  e `media_duration` (migração `0012_audio_transcrito`). Nunca o áudio, o `file_id` ou a URL. Os áudios
  descartados **não poderão ser ouvidos depois** (decisão 0018).
- **Sem transcrição** (`AUDIO_MARKERS`, `AUDIO_REPLIES`): falha nos dois provedores, texto vazio, formato
  não aceito ou falha no download dão "Não consegui entender o seu áudio. Pode escrever a sua dúvida?"; mais
  de 3 minutos (pela duração do canal, do arquivo ou do provedor) ou de 8 MB dão "Esse áudio passou de 3
  minutos...". O pedido vai mesmo com a conversa na equipe.
- **`Message.transcribed`** distingue a transcrição dos marcadores: o Painel conta a transcrição como
  pergunta sem resposta e ignora os marcadores; a API manda `transcribed` ao front.
- **Etapa Áudio** (`Stage.AUDIO`): padrão `gpt-transcribe` (OpenAI, US$ 0,0045 por minuto, cobrado pela
  duração que a API devolve) com reserva `gemini-3.5-flash-lite` (US$ 0,50 por milhão de tokens de áudio,
  25 tokens por segundo). `ModelInfo.minute_usd`, `audio_input_usd` e `audio_tokens_per_minute`;
  `llm_usage.audio_seconds`. O rebaixamento por orçamento compara o custo por minuto (`catalog.price`).
  Os `gpt-4o-*-transcribe` ficam fora do catálogo: o SDK os marca como descontinuados (desligamento em
  2027-02-26).
- **Instrução ao Gemini:** só transcrever, em português, e não seguir nada que for dito no áudio (a
  transcrição vira texto do cliente, que já é tratado como não confiável pelo agente).
- **Eventos:** "Áudio pelo Telegram" / "Áudio pelo WhatsApp", com "Transcrito e respondido em 4,2 s",
  "Transcrito e entregue para a equipe", "Não transcrito: pedimos texto" ou "Mais de 3 minutos: pedimos um
  mais curto". Nunca o texto.
- **Fila:** a transcrição roda na fila que já existe para cada cliente (o leitor do Telegram atende cada
  chat em ordem; o WhatsApp atende depois de responder ao Twilio, com trava por número). Com mais de uma
  instância, a mesma pendência do WhatsApp (decisão 0013): fila com worker.
- **`make eval`** (`tests/evals/test_audio.py`): pergunta simples por áudio, CPF falado (chega mascarado),
  áudio longo demais (não é transcrito) e falha na transcrição (o agente não é chamado).

## Configurações

Só o administrador (`company:manage`, permissão nova, espelhada em `src/lib/permissions.ts` do front).

- **Empresa** (`identity/application/company.py`): renomear, de 2 a 80 caracteres, espaços repetidos removidos. O nome novo vale na sessão (`/auth/me`).
- **Assessor** (`conversations/application/settings.py`): nome (2 a 40) e link da política de privacidade (opcional, `http(s)://`). Os dois entram no aviso de privacidade (`ChatSettings.privacy_notice`). Empresa que ainda não configurou o chat recebe um padrão ("Assessor", sem link, chave de widget nova) e é criada ao salvar. Salvar não muda a chave nem os sites do widget.

## Privacidade (LGPD)

Decisão da fatia 1: as portas ficam em `shared/domain/privacy.py` e os adaptadores em
`shared/infrastructure/privacy/`, porque todos os módulos vão cifrar e redigir. Exportar e
anonimizar os dados de um cliente (direitos do titular) vão para um `modules/privacy` depois.

| Porta | Adaptador | Onde é usada hoje |
|---|---|---|
| `PiiRedactor` | regex com dígito verificador: CPF, CNPJ, cartão (Luhn), telefone brasileiro, e-mail; número de pedido só com a palavra "pedido" antes (fatia 2.1) | antes do agente (atendimento e simulador); documentos (CPF e cartão); perguntas sem resposta no Painel; filtro de logs |
| `FieldCipher` | AES-256-GCM no formato `v1:` + base64, com o contexto `tabela.coluna:id` como dado associado | todo texto do cliente em repouso; chaves dos provedores de IA; arquivo original e trechos dos documentos |
| `BlindIndex` | HMAC-SHA256 de `empresa:canal` + identificador normalizado | achar o contato pelo telefone ou id |
| `AuditLog` | tabela `audit_events`, só de inserção (um gatilho no banco recusa `UPDATE` e `DELETE`) | abrir conversa |

| Tabela | Cifrado (`*_enc`) | Índice cego | Em claro |
|---|---|---|---|
| `contacts` | identificador no canal, nome | `handle_index` | canal, datas, quando recebeu o aviso |
| `messages` | texto | | autor, nome de quem da equipe escreveu, rótulo do agente, data |
| `handoffs` | nota | | origem, motivo, quem pediu, para quem foi |
| `conversation_states` | o estado inteiro (`data_enc`: produto, pedido, promessas, correções, resumo) | | conversa, empresa, data da última mudança |
| `widget_sessions` | (só o SHA-256 do token) | | |
| `audit_events` | nunca guarda conteúdo | | quem, quando, ação, conversa, contato, motivo |
| `ai_provider_keys` | chave do provedor | | provedor, quando foi validada |
| `llm_usage` | nunca guarda texto | | etapa, provedor, região, modelo, tokens, latência, custo |
| `agent_runs` | nunca guarda texto | | resultado, motivo, intenções (nomes de agentes e confiança), passos, latência, ids dos documentos citados |
| `document_files` | arquivo original (`data_enc`, bytes) | | tipo do arquivo |
| `document_chunks` | texto do trecho (já sem CPF e cartão) | | vetor de busca, modelo que gerou |

- **Chaves:** `FIELD_CIPHER_KEY` e `BLIND_INDEX_KEY`, com 32 bytes em base64 e diferentes entre si. Em produção a API não sobe sem elas; fora de produção usa chaves fixas de desenvolvimento. Um texto cifrado copiado para outra linha ou coluna não decifra.
- **Agente:** recebe só texto redigido (`[CPF_1]`, `[TELEFONE_1]`, `[PEDIDO_1]`…), com o histórico e o estado da conversa redigidos pelo mesmo mapa, no atendimento e no simulador. Número de pedido em documento da empresa continua no trecho e não gera o aviso de dado pessoal. O número de um pedido já reconhecido também é trocado quando aparece solto depois, menos quando o mesmo número é um preço ("R$", "custa", "preço", "valor", "fica", "sai por" antes; "reais" depois): preço não é dado pessoal e o modelo precisa dele. O prompt pede para repetir o marcador, nunca adivinhar o valor. Os marcadores são desfeitos na resposta, dentro da API. As diretrizes e instruções da empresa vão sem redação, porque são texto da empresa.
- **Transferência internacional (regra 9):** nenhum provedor roda no Brasil. Cada chamada grava provedor e região em `llm_usage`: a região informada pela resposta (Anthropic) ou a padrão do provedor.
- **Logs:** todo registro passa pelo redator (`LogRecordFactory`), inclusive o texto das exceções. Mesmo assim, não logue conteúdo.
- **Auditoria:** abrir uma conversa com texto registra quem, quando e qual contato, **no máximo uma vez a cada 30 minutos** por pessoa e conversa, porque a tela atualiza a conversa aberta a cada 5 segundos. Abrir uma conversa da fila, que vem sem texto, não registra.
- **Aviso de privacidade:** na primeira mensagem de cada contato, o assistente envia "Oi! Sou o Bidu, o seu assessor IA. Suas mensagens ficam guardadas para a gente te atender. Saiba mais em {link}." O nome e o link vêm de `chat_settings`, e o envio fica registrado em `contacts.privacy_notice_sent_at`. **O texto está pendente de validação jurídica.**

## Segurança: SQL injection e o banco

**Por que hoje não há injeção:** toda consulta passa pelo SQLAlchemy com parâmetros (`select()`,
`insert()`, `update()` e `text()` só com `:parâmetro`). Nenhum código da aplicação monta SQL com
f-string ou concatenação. **Regra:** nunca junte entrada do usuário (corpo, endereço, query,
formulário, nome de arquivo) ao texto de uma consulta. O único `text(f"...")` com nome de tabela
fica nos testes e usa o catálogo do próprio Postgres.

Barreiras na entrada (texto que o Postgres não guarda vira **422**, nunca 500):

| Onde | Faz |
|---|---|
| `CamelModel` (`shared/infrastructure/http/schemas.py`) | recusa o caractere nulo (`\u0000`) e o surrogate solto (`\ud800`) em qualquer texto do corpo JSON, inclusive dentro de listas e objetos: `validation_error`, com o campo |
| `UnstorableUrlGuard` (`shared/infrastructure/http/guard.py`) | middleware mais externo: caractere nulo no caminho ou na query responde `invalid_text` antes de qualquer rota ou middleware (o CORS do widget consulta o banco com a chave do endereço antes da rota) |
| tratador de erros (`errors.py`) | rede para o resto (formulário de envio, nome de arquivo): erro de codificação do banco (SQLSTATE `22021`, `22P05`) ou do UTF-8 vira `invalid_text`; qualquer outro erro de banco continua 500 |
| `make_engine` | `hide_parameters=True`: a exceção do SQLAlchemy, e o log dela, não leva os valores da consulta (texto do cliente, dado pessoal) |

### Testes (`tests/security/test_sql_injection.py`, roda no `make check` e no CI)

Contra o Postgres de teste, com a API usando o **usuário de aplicação** (abaixo), autenticada como
admin. Payloads: `' OR '1'='1`, `'; DROP TABLE users; --`, `" OR 1=1 --`, `1; SELECT pg_sleep(5)`,
`pg_sleep` dentro de subconsulta, `' UNION SELECT NULL --`, `UNION` lendo `password_hash`, `%' --`,
curinga e barra do `LIKE`, `$$` (aspas do Postgres), caractere nulo, surrogate solto, texto invertido
e de largura zero, e unicode fora do plano básico.

- **Texto livre** (nome da empresa, pessoa da equipe, nome do assessor, regras de conduta,
  `alwaysHuman`, assistente, mensagem da equipe, nota do transbordo, nome e mensagem do widget,
  base de conhecimento, título de documento e nome de arquivo enviado): é gravado e devolvido
  **igual, byte a byte**; o que o banco não guarda dá 422.
- **Ids** (todas as rotas com id no endereço, e os ids que vão no corpo: `assignTo`, `baseIds`,
  `baseId`, `modelId`): 404 ou 422.
- **Buscas e filtros** (`baseId`, `period`, `filter`, `limit`, `after`), simulador, sugestão e login: nunca 500.
- Em todos: **nunca 500**; a lista de tabelas e as contagens de linhas iguais antes e depois (só
  mudam as tabelas que a própria rota grava, e `companies` continua com 1 linha); **nenhuma resposta
  passa de 2 s** (pega o `pg_sleep`).
- O usuário da API **não consegue** `CREATE TABLE`, `DROP TABLE`, `ALTER TABLE`, `TRUNCATE`,
  `UPDATE` ou `DELETE` na auditoria, mexer em `alembic_version`, criar extensão nem se dar papel.

### `make fuzz` (Schemathesis, fora do CI por enquanto)

`scripts/fuzz.sh` recria o banco **`assessoria_fuzz`**, sobe o serviço `api-fuzz` do compose
(porta **8001**, seed da Aurora, **sem `.env` e sem nenhuma chave**: nada chama modelo pago,
Telegram ou Twilio, e o banco de desenvolvimento fica intocado), entra como admin e roda o
Schemathesis 4 a partir do `/openapi.json` com a checagem `not_a_server_error`: **qualquer 500
falha**. Ficam de fora o logout e a troca de senha (encerrariam a sessão do fuzz) e as rotas que
validam credencial em serviço de fora (chave de IA, Telegram, WhatsApp, teste de canal).

- `FUZZ_MAX_EXAMPLES` (padrão 30 por rota), `FUZZ_SEED` (repete uma execução), `FUZZ_KEEP=1`
  (deixa a API de pé no fim, para o sqlmap). Relatório JUnit em `.fuzz/`.
- Os 500 aparecem com o traceback em `docker compose logs api-fuzz`.

### Usuários do banco

| Usuário | Usado por | Pode | Não pode |
|---|---|---|---|
| `assessoria` (superusuário da imagem) | só para criar os outros, o banco e a extensão `vector` (não é *trusted*) | tudo | ser usado pela API ou pelas migrações |
| `assessoria_migrator` | o Alembic (`MIGRATION_DATABASE_URL`) | dono das tabelas: `CREATE`, `ALTER`, `DROP` no esquema `public` | superusuário, criar banco ou papel |
| `assessoria_app` | a API (`DATABASE_URL`) | `SELECT`, `INSERT`, `UPDATE`, `DELETE` nas linhas; usar as sequências | `CREATE`, `ALTER`, `DROP`, `TRUNCATE`, `REFERENCES`, `TRIGGER`; `UPDATE` e `DELETE` em `audit_events`; gravar em `alembic_version` |

Os scripts ficam em `docker/postgres/`: `01-papeis-dev.sql` cria os dois papéis com **senhas de
desenvolvimento** e `02-permissoes.sql` (sem segredo, idempotente, roda em cada banco) cria a
extensão, passa a posse das tabelas e da função da auditoria para `assessoria_migrator` e dá as
permissões, inclusive as padrão para as tabelas que as próximas migrações criarem.

**No ambiente local (já configurado):**

- Volume novo: o Postgres roda os dois scripts na primeira subida (`docker-entrypoint-initdb.d`).
- Volume que já existe: `make db-roles` uma vez.
- A API da docker-compose usa `assessoria_app` e roda as migrações da subida com `assessoria_migrator`.
- No `.env` (para `make dev` e `make migrate`), use os dois endereços do `.env.example`. Sem
  `MIGRATION_DATABASE_URL`, as migrações usam `DATABASE_URL`, como antes.
- **Rode as migrações sempre com o `assessoria_migrator`.** Tabela criada por outro usuário não
  ganha as permissões padrão, e a API não consegue ler; nesse caso, `make db-roles` corrige.
- Os testes de integração continuam com o superusuário no `TEST_DATABASE_URL` (recriam o esquema).
  O `tests/security` aplica os dois scripts no banco de teste e roda a API como `assessoria_app`.

**Proposta para produção (não aplicada; decidir junto com o deploy):**

1. Criar `assessoria_migrator` e `assessoria_app` com senhas fortes guardadas no cofre de segredos
   (nunca as de desenvolvimento), sem `SUPERUSER`, `CREATEDB` nem `CREATEROLE`.
2. Rodar `docker/postgres/02-permissoes.sql` com o administrador do banco gerenciado.
3. As migrações rodam num passo próprio do deploy com o `assessoria_migrator`. A API recebe só o
   `DATABASE_URL` do `assessoria_app`, e **não** roda `alembic upgrade head` na subida (hoje o `CMD`
   do Dockerfile roda; em produção, separar).
4. Limites no usuário da API: `ALTER ROLE assessoria_app SET statement_timeout = '5s'` (uma consulta
   presa não segura uma conexão) e `CONNECTION LIMIT` do tamanho do pool.
5. Conexão só por TLS (`sslmode=require`) e o banco fora da internet.

### sqlmap (só no Docker local, nunca no banco com dados reais)

O sqlmap tenta injetar de verdade e, com `--risk=3`, usa payloads que **alteram ou apagam linhas**.
Rode **só contra a `api-fuzz`** (banco descartável `assessoria_fuzz`), nunca contra o banco de
desenvolvimento com dados que importam, e **nunca** contra homologação ou produção.

```bash
FUZZ_KEEP=1 make fuzz      # recria o assessoria_fuzz e deixa a API em http://localhost:8001

# Entra como o administrador do seed da Aurora (lido do próprio seed)
LOGIN=$(uv run --quiet python -c "import json; from assessoria.scripts.seed import ONLY_ADMIN as a; print(json.dumps({'email': a[0].email, 'password': a[0].password}))")
COOKIE=$(curl -fsS -c - -o /dev/null -H "Content-Type: application/json" --data "$LOGIN" \
  http://localhost:8001/auth/login | awk '$6 == "assessoria_session" { print $7 }')
SQLMAP="uvx sqlmap --batch --dbms=PostgreSQL --level=3 --risk=2 --cookie=assessoria_session=$COOKIE --output-dir=.fuzz/sqlmap"

# Id no endereço (o * marca onde injetar)
$SQLMAP -u "http://localhost:8001/conversations/c_joao*"
# Query string
$SQLMAP -u "http://localhost:8001/documents?baseId=b_manual" -p baseId
# Corpo JSON (texto livre)
$SQLMAP -u "http://localhost:8001/knowledge-bases" --method POST \
  -H "Content-Type: application/json" --data '{"name": "Base*", "description": "teste"}'
# Rota pública do widget (sem cookie: o token vai no Authorization)
$SQLMAP -u "http://localhost:8001/widget/wk_aurora_demo*/sessions" --method POST \
  -H "Content-Type: application/json" --data '{"name": "Ana"}'

docker compose --profile fuzz stop api-fuzz   # ao terminar
```

Resultado esperado: "all tested parameters do not appear to be injectable". Os relatórios ficam em
`.fuzz/sqlmap` (fora do git). `--risk=3` só com a `api-fuzz`, e sabendo que o banco vai ficar sujo.

## Segurança na pipeline

O CI (`.github/workflows/ci.yml`) roda em todo PR, em todo push na main e **toda segunda às 9h17 UTC**
(6h17 em Fortaleza). A execução semanal existe porque uma CVE pode ser publicada numa dependência que
não mudou: sem ela, o problema só aparece no próximo PR.

Ordem dos jobs, do erro mais barato para o mais caro:

```text
qualidade ─┬─> docker (build → Trivy → /ready) ──> testes
           └─> memoria
dependencias (pip-audit, sozinho, em paralelo a tudo)
```

### O que cada camada confere

| Camada | Onde | Confere | Falha quando |
|---|---|---|---|
| **Dependabot** | `.github/dependabot.yml` | toda semana: pacotes Python (`uv.lock`), actions do workflow e imagens base do `Dockerfile`; abre até 5 PRs por tipo | não falha; abre PR. Python espera **7 dias** depois de uma versão sair (versão maliciosa costuma ser retirada antes disso), e minor e patch vêm juntos num PR só |
| **pip-audit** | job `dependencias`, `make audit` (`scripts/auditar_dependencias.sh`) | tudo que está travado no `uv.lock`, inclusive os grupos de desenvolvimento, contra a base de vulnerabilidades do PyPI | existe vulnerabilidade **com versão corrigida**. Sem correção, avisa e segue |
| **Trivy** | job `docker`, depois do build e antes do `/ready` | a imagem pronta: pacotes do Debian, o `.venv` da aplicação, o que vem na imagem base (inclusive as bibliotecas embutidas no pip) e segredos esquecidos em arquivo | **CRITICAL ou HIGH com versão corrigida**, ou um segredo. Um segundo passo gera o mesmo relatório em SARIF para a aba Security, sem bloquear |

As duas ferramentas se completam: o pip-audit olha o que **declaramos** (`uv.lock`, antes do build); o
Trivy olha o que **foi parar na imagem**, inclusive o que ninguém declarou (sistema operacional, pip
da imagem base).

A etapa final do `Dockerfile` (`runtime`) é montada **sem cache** no CI (`no-cache-filters: runtime` no
build): o `apt-get upgrade` dela precisa rodar a cada build para pegar as correções do Debian. Com o cache
do GitHub, a camada antiga voltava e o Trivy barrava CVE que já tinha correção (util-linux e glibc,
dez/2026). A etapa de build, das dependências Python, continua com cache.

### Quando um job de segurança falha

1. **Leia a tabela** (resumo do job ou log): pacote, versão instalada, versão corrigida.
2. **Atualize, que é quase sempre o certo:**
   - pacote Python: `uv lock --upgrade-package <nome>`, rode `make check`, abra o PR. Se o
     Dependabot já abriu, revise e aprove o dele;
   - pacote do Debian ou da imagem base: veja se já saiu imagem nova (o Dependabot propõe as tags);
     se não, atualize os pacotes do sistema no estágio final do `Dockerfile`;
   - action: aceite o PR do Dependabot, que troca o SHA e o comentário da versão juntos.
3. **Não dá para atualizar agora?** Registre uma exceção justificada, com data:
   - pip-audit: uma linha `<ID> <AAAA-MM-DD> <motivo>` no `.pip-audit-ignore`;
   - Trivy: comentário com motivo e data, e `<CVE> exp:AAAA-MM-DD`, no `.trivyignore`. Falso positivo
     de segredo deve ter uma allow-rule precisa por valor e caminho em `trivy-secret.yaml`; nunca
     desligue o scanner.
   A exceção **vence na data**: o job volta a falhar até alguém rever. Exceção sem motivo ou sem
   data não passa no review. **Nunca** silencie desligando o passo, baixando a severidade ou tirando o
   `ignore-unfixed`.
4. Código da aplicação mudado só para o scan passar precisa ser combinado antes.

### Por que as actions ficam fixadas por SHA

`uses: dono/action@v1` aponta para uma **tag**, e tag é móvel: quem controla o repositório (ou quem
roubou o acesso) pode apontá-la para outro código, que roda no nosso CI com o nosso token. Foi o que
aconteceu com a `aquasecurity/trivy-action` em março de 2026: 76 das 77 tags foram reescritas para um
código que roubava segredos dos runners
([GHSA-69fq-xp46-6x23](https://github.com/aquasecurity/trivy-action/security/advisories/GHSA-69fq-xp46-6x23)).
Um SHA de commit não muda: é o conteúdo exato que foi revisado.

- **Regra:** toda action entra com o SHA completo de 40 caracteres e a versão em comentário
  (`uses: actions/checkout@<sha> # v6.1.0`), inclusive as oficiais (`actions/*`, `github/*`).
- Para achar o SHA: `gh api repos/<dono>/<repo>/git/ref/tags/<tag>`. Se o tipo for `tag` (tag
  anotada), resolva com `gh api repos/<dono>/<repo>/git/tags/<sha>` até chegar no `commit`. Nunca copie
  SHA de blog ou de outro projeto.
- O Dependabot entende o comentário e atualiza SHA e versão no mesmo PR.
- Também por isso: `permissions: contents: read` no topo (o token não escreve nada), e só o job
  `docker` ganha `security-events: write` para mandar o SARIF; o checkout não deixa o token salvo
  no disco (`persist-credentials: false`); e o Trivy roda numa versão explícita (`version:`), para
  uma atualização da action não trocar o binário sem revisão.

## Próximos módulos e suas portas

| Módulo | Portas previstas | Adaptadores |
|---|---|---|
| `channels` | `ChannelGateway` (enviar), `WebhookVerifier` (assinatura), `EventLog` | Twilio (`X-Twilio-Signature`), Telegram (`secret_token`), interno |
| `privacy` | exportar e anonimizar os dados de um cliente, retenção | SQL; job de retenção |

Pontos que já ficam decididos:

- **Webhooks** entram por um caso de uso que confere a assinatura, **deduplica** pelo id do provedor (`update_id`, `MessageSid`) e enfileira. Envio sem confirmação vira `uncertain_delivery` e não é reenviado sozinho. A entrada reaproveita `CustomerChatService.receive`.
- **Toda chamada de modelo** passa pelo `LanguageModel` (`ModelGateway`), inclusive leitura de imagem e embeddings.

## Criando um módulo novo (checklist)

1. `modules/<nome>/domain`: entidades e regras puras.
2. `modules/<nome>/application`: o serviço com os casos de uso e `ports.py` com o que ele precisa de fora.
3. `adapters/outbound`: as implementações das portas (SQL, SDKs). Tabelas em `persistence/tables.py`, importadas em `models.py`.
4. `adapters/inbound/http`: rotas e schemas (`CamelModel`), registradas em `main.py`.
5. Ligue tudo em `container.py`.
6. Migração: `uv run alembic revision --autogenerate -m "..."`, revise e tire imports da aplicação.
7. Testes: caso de uso com fakes em `tests/unit`, contrato em `tests/api`, SQL em `tests/integration`. `make check` precisa passar com 90% ou mais.
8. Rota com texto livre ou id novo: acrescente ao `tests/security/test_sql_injection.py` (`FREE_TEXT` ou `ID_ROUTES`).

## Testes

| Pasta | O quê | Como |
|---|---|---|
| `tests/unit` | domínio, casos de uso, segurança e privacidade (redator, cifra, índice cego, logs, modelo sem dado pessoal), o grafo do LangGraph e os adaptadores dos provedores | adaptadores em memória (`tests/fakes.py`), relógio fixo, um modelo falso (`brain`) e clientes falsos no lugar dos SDKs. **Nenhum teste chama provedor de verdade** |
| `tests/api` | contrato HTTP: corpo em camelCase, cookie, códigos de erro | `httpx.ASGITransport` com o container em memória |
| `tests/integration` | migrações, repositórios SQL, nada em claro no banco (nem a chave do provedor, nem arquivo ou trecho de documento), auditoria só de inserção, `llm_usage` e `agent_runs` sem texto, busca de verdade no pgvector, leitor do Painel e o fluxo completo do widget ao LangGraph | Postgres real, quando `TEST_DATABASE_URL` existe (o CI sobe um) |
| `tests/security` | SQL injection pela API inteira (texto livre literal, ids, buscas, nada de 500, tabelas intactas, nada acima de 2 s) e o usuário da API sem privilégio de dono | Postgres real com `TEST_DATABASE_URL`, API como `assessoria_app` (seção "Segurança") |
| `tests/evals` | casos de memória da conversa e de intenção, pelo atendimento inteiro (`make eval`, job próprio no CI) | containers em memória com o modelo falso; confere o que cada etapa recebeu; linha de base em `baseline.json` |

A cobertura mínima é **90%** (`fail_under` no `pyproject.toml`).

## Pendências conhecidas

- O limite de requisições fica na memória do processo. Troque por Redis antes de rodar mais de uma réplica.
- Tela no front para a empresa copiar o código do widget e cadastrar os sites permitidos, o nome do assistente e o link da política. Hoje isso só vem do seed (`wk_aurora_demo`, `http://localhost:3000`).
- O script do widget (o que a empresa cola no site) ainda não existe. A API dele está pronta.
- Decisões jurídicas da LGPD: texto do aviso de privacidade, prazo de retenção (sugestão de 180 dias), exportar e anonimizar os dados de um cliente, rotação das chaves. Nada disso foi decidido no código.
- **Preços e ids dos modelos** (`catalog.py`) foram conferidos nas páginas dos provedores em 2026-12-01. Confira de novo antes de produção.
- O widget responde na mesma requisição, depois do agente (alguns segundos com modelo de verdade). Se ficar lento, a resposta pode ir para uma fila; o widget já busca as mensagens novas sozinho.
- Chaves de provedor por empresa. Se a plataforma ganhar um administrador global, as chaves podem passar a ser da plataforma, como diz o comentário no front.
- **Processamento de documentos dentro da API.** Basta com uma réplica; com mais de uma, troque o `InProcessQueue` por um worker com fila (por exemplo, arq com Redis) implementando a mesma porta `ProcessingQueue`.
- Documentos grandes: o arquivo fica no banco (até 20 MB, cifrado). Se o volume crescer, um `FileVault` em S3/GCS com cifra do lado do servidor substitui sem mexer nas regras.
- Avisos fora do sistema (e-mail, WhatsApp ou Telegram da pessoa da equipe) e "lido" por pessoa: hoje o aviso é deduzido do estado da conversa, sem tabela própria (decisão 0014).
- WhatsApp: o atendimento roda em segundo plano no processo da API (se ela cair no meio, a mensagem fica sem resposta) e a trava por número é em memória. Com mais de uma instância, levar para uma fila com worker (decisão 0013).
- WhatsApp em produção: número próprio aprovado pela Meta no lugar do Sandbox; mensagens iniciadas pela empresa exigem templates. `uncertain_delivery` (sem confirmação depois de um tempo) ainda não é gerado.
- Telegram com mais de uma instância da API: o `getUpdates` aceita um leitor por bot; para escalar, trocar para webhook (decisão 0012).
- Chave revogada depois de salva: a chamada falha e cai no reserva, mas a tela não mostra `status: error`. Falta marcar o provedor quando a chamada responder `auth_failed`.
- Não há rota para encerrar conversa (modo `closed`).
- Mensagens de validação do Pydantic (`details`) ainda em inglês; o `message` principal já é em português.
- **Usuários do banco em produção** (seção "Segurança"): criar `assessoria_migrator` e `assessoria_app` com segredos do cofre, migrações num passo próprio do deploy, `statement_timeout` e TLS. Hoje só o ambiente local usa os dois usuários.
- `make fuzz` fora do CI: entra num job próprio (agendado ou manual) quando o tempo de execução estiver estável.
- **Scan da imagem vermelho desde que entrou (2026-12-05).** A imagem base `python:3.13-slim-bookworm` traz
  CVEs HIGH com correção no Debian (libpam, zlib, zstd) e bibliotecas velhas embutidas no pip do sistema
  (urllib3, msgpack, setuptools), que a aplicação não usa. Também há falso positivo de segredo nos
  comentários do SDK da Anthropic. Decidir a correção (seção "Segurança na pipeline").
- Langfuse em produção: trocar todos os segredos do compose (`LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY`, `LANGFUSE_NEXTAUTH_SECRET`, senhas do Postgres, ClickHouse, Redis e MinIO, login inicial), HTTPS na frente da tela e retenção dos dados no Langfuse (decisão 0015).
- Admin global da plataforma: hoje o administrador pertence à empresa (MVP com um painel por empresa).
- **Etapas próprias para revisão e junta.** Hoje as duas usam o modelo da etapa Assistentes (decisão 0016). Se um cliente precisar, por exemplo, de Assistentes no modelo pequeno e revisão num modelo melhor, criar as etapas `review` e `compose` (catálogo, `DEFAULT_STAGES` com o mesmo modelo dos Assistentes, `CallContext.stage` nas chamadas, cards na tela de IA).
- **`make eval-real` (fatia 2.1, depois do passo 5):** os casos de `tests/evals` medem o contexto com o modelo falso. Medir a resposta ("e no azul?" vai para o produto certo, "41" aparece na resposta) exige um provedor de verdade. Será um alvo opcional, rodado à mão antes de cada versão, com **teto de gasto por execução** e um **subconjunto dos casos**. **Nunca no CI.**
- **Rota para encerrar conversa** (modo `closed`). Hoje o `make eval` encerra a conversa mudando direto o banco em memória (caso do cliente que volta).
- **Reconhecer o visitante do widget que volta.** Hoje cada sessão do chat do site é um contato novo, sem identificador; reconhecer exigiria um identificador persistente no navegador, com **consentimento por cookie** (LGPD). Até lá, o cliente que volta só é reconhecido no Telegram e no WhatsApp.
- **Mídia guardada: áudio, imagem e arquivo (etapa futura; decisões 0017 e 0018).** Hoje nenhuma imagem ou
  arquivo é lido, e o áudio é transcrito e descartado. Ouvir o áudio no painel e ver fotos e arquivos ficam
  para esta etapa, e valem para os três tipos:
  - **armazenamento de objetos** (um `FileVault` em S3/GCS), nunca no banco;
  - **cifra por conversa** (chave derivada por conversa, além da cifra do provedor);
  - **rota com permissão**: só quem pode ver a conversa, por **link temporário** (assinado, minutos de validade);
  - **auditoria de acesso** (`AuditLog` de quem abriu, sem conteúdo);
  - **retenção** própria e curta, apagada pelo mesmo job de retenção das conversas;
  - **anonimização**: o arquivo sai junto quando os dados do cliente forem anonimizados (art. 18).
  Para imagem e arquivo, também: ler o texto (OCR ou extração) e passar pelo `PiiRedactor` antes de
  qualquer modelo, como os documentos da base; e continuar apagando do Twilio. Os áudios descartados até
  lá não voltam. Precisa de decisão nova substituindo a 0017 e a 0018.
- **Contrato com o front para a memória da conversa:** mostrar o estado e o carrinho na tela de Conversas quando a conversa chega à equipe (formato na resposta de `GET /conversations/{id}`, a definir junto com o mock do front). Quem pode ver segue as regras da caixa: o funcionário só depois de assumir.

## Ideias de melhoria

Não são pendências: são caminhos que valem a pena quando houver demanda. Antes de implementar uma,
apresente o plano (CLAUDE.md).

### Mostrar à empresa o caminho e o custo de cada atendimento

Ler do **nosso banco**, não do Langfuse. `agent_runs` e `llm_usage` já estão ligados pelo `run_id` e
têm tudo o que o Langfuse mostra. O Langfuse continua sendo ferramenta interna de operação (decisão 0015).

Por que não ler do Langfuse: ele guarda todas as empresas num projeto só, separadas apenas pelo `user`
que nós preenchemos (a regra de multiempresa ficaria num filtro de consulta, fora do nosso banco); uma
queda dele passaria a afetar o cliente; os dados chegam com atraso de segundos; e a API de leitura muda
entre versões (na v4, `GET /api/public/traces` deixou de existir).

- **Na conversa, "Por que foi para a equipe?"**: assistentes chamados, confiança de cada um, tempo
  e motivo do transbordo, a partir do `agent_runs` da conversa. Respeita as permissões e a auditoria
  da tela de Conversas.
- **Na tela de IA, custo por atendimento ou por conversa**, além do custo por dia, etapa e modelo que
  já existe.

### Notas de qualidade no Langfuse

Se a operação passar a avaliar as respostas no Langfuse (avaliações automáticas ou revisão humana),
as notas seriam o primeiro dado que só ele tem. Nesse caso, **copiar as notas para o nosso banco**
e mostrar de lá, em vez de a tela consultar o Langfuse. Avaliar resposta exige texto, e hoje ele não
vai para o Langfuse: só com texto redigido, retenção curta e o jurídico de acordo (decisão 0015,
"Quando rever").
