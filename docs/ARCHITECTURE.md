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
│   ├── domain/              # erros de negócio, perfis e permissões, Clock, ids
│   └── infrastructure/      # banco (engine, Base, UtcDateTime) e HTTP (erros, CamelModel)
├── modules/
│   └── identity/            # sessão (auth) e equipe
│       ├── domain/          # Company, User, Session, Actor, regra de senha
│       ├── application/     # AuthService, TeamService e as portas (ports.py)
│       └── adapters/
│           ├── inbound/http/        # rotas FastAPI e schemas (camelCase)
│           └── outbound/            # Argon2, tokens, persistência SQLAlchemy
└── scripts/seed.py          # dados de demonstração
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
- O front chama `/api/*` e o Next reescreve para esta API **sem o prefixo**, no mesmo domínio. Por isso não há CORS e o cookie é de primeira parte.
- Sessão em cookie `assessoria_session`: `HttpOnly`, `SameSite=Lax`, `Secure` em produção. O banco guarda só o SHA-256 do token.
- Contratos atendidos hoje:

| Rota | Uso |
|---|---|
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/password` | sessão e primeiro acesso |
| `GET/POST /team/members`, `PATCH /team/members/{id}`, `POST /team/members/{id}/reset-password` | equipe |
| `GET /team/assignees` | quem pode receber conversa transferida |
| `GET /health` | verificação de saúde |

Os demais contratos estão descritos no `docs/ARCHITECTURE.md` do front, por tela.

## Regras de identidade (já implementadas)

- Login por e-mail (único, sempre em minúsculas). E-mail inexistente e senha errada respondem igual, no mesmo tempo (`invalid_credentials`).
- Desativado não entra (`403 account_disabled`) e perde as sessões abertas na hora.
- Senha: pelo menos 8 caracteres, com letra e número, igual ao front. Hash com **Argon2id**.
- Senha provisória marca `mustChangePassword`; redefinir a senha também derruba as sessões.
- Gerente cuida de gerentes e funcionários; administradores, só outro administrador (`403 admin_only`).
- Ninguém muda o próprio perfil ou acesso (`409 self_change`); a empresa nunca fica sem administrador ativo (`409 last_admin`).
- Pessoa de outra empresa é tratada como inexistente (`404`), para não revelar ids.

## Próximos módulos e suas portas

| Módulo | Portas previstas | Adaptadores |
|---|---|---|
| `conversations` | `ConversationRepository`, `MessageSender` | SQL; envio pelo canal de origem |
| `knowledge` | `DocumentRepository`, `FileStorage`, `TextExtractor` (PDF e OCR), `Embedder`, `VectorIndex` | SQL; disco ou S3/GCS; OCR do provedor; pgvector |
| `agents` | `AgentConfigRepository`, `AgentRuntime` | SQL; **LangGraph** (roteador com saída estruturada, especialistas em paralelo com `Send`, `compose` e `guard` de transbordo) |
| `ai` | `LLMProvider` (chat e saída estruturada), `UsageRecorder`, `PriceTable`, `SecretStore` | OpenAI, Gemini e Anthropic; tabela `llm_usage`; chaves cifradas |
| `channels` | `ChannelGateway` (enviar), `WebhookVerifier` (assinatura), `EventLog` | Telegram (`secret_token`), Twilio (`X-Twilio-Signature`), interno |
| `reports` | consultas de leitura (sem portas de escrita) | SQL agregado |

Pontos que já ficam decididos para esses módulos:

- **Webhooks** entram por um caso de uso que confere a assinatura, **deduplica** pelo id do provedor (`update_id`, `MessageSid`) e enfileira. Envio sem confirmação vira `uncertain_delivery` e não é reenviado sozinho.
- **Toda chamada de modelo** passa pelo `LLMProvider` e grava em `llm_usage` (empresa, conversa, agente, etapa, provedor, modelo, tokens, latência, se foi reserva, custo pela tabela de preços).
- **Detecção de "falar com uma pessoa"** vem da intenção do roteador, nunca de palavra solta (o front tem o caso "frete para João Pessoa").

## Criando um módulo novo (checklist)

1. `modules/<nome>/domain`: entidades e regras puras.
2. `modules/<nome>/application`: o serviço com os casos de uso e `ports.py` com o que ele precisa de fora.
3. `adapters/outbound`: as implementações das portas (SQL, SDKs). Tabelas em `persistence/tables.py`, importadas em `models.py`.
4. `adapters/inbound/http`: rotas e schemas (`CamelModel`), registradas em `main.py`.
5. Ligue tudo em `container.py`.
6. Migração: `uv run alembic revision --autogenerate -m "..."`, revise e tire imports da aplicação.
7. Testes: caso de uso com fakes em `tests/unit`, contrato em `tests/api`, SQL em `tests/integration`. `make check` precisa passar com 90% ou mais.

## Testes

| Pasta | O quê | Como |
|---|---|---|
| `tests/unit` | domínio, casos de uso, segurança | adaptadores em memória (`tests/fakes.py`) e relógio fixo |
| `tests/api` | contrato HTTP: corpo em camelCase, cookie, códigos de erro | `httpx.ASGITransport` com o container em memória |
| `tests/integration` | migrações, repositórios SQL e o fluxo completo com Argon2 | Postgres real, quando `TEST_DATABASE_URL` existe (o CI sobe um) |

A cobertura mínima é **90%** (`fail_under` no `pyproject.toml`).

## Pendências conhecidas

- Limite de tentativas no login (rate limit por e-mail e IP) antes de expor na internet.
- Mensagens de validação do Pydantic (`details`) ainda em inglês; o `message` principal já é em português.
- Admin global da plataforma: hoje o administrador pertence à empresa (MVP com um painel por empresa).
