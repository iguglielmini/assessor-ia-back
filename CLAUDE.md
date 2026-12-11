# AssessorIA (backend)

Plataforma multiagente de atendimento para qualquer tipo de empresa. O cliente final escreve pelo
WhatsApp (Twilio), pelo Telegram ou pelo chat interno. Uma recepção (roteador) entende o assunto,
passa para assistentes especialistas que respondem com base no conhecimento da empresa e, quando
não resolve, transfere para uma pessoa da equipe. Os dados de demonstração são da Aurora Calçados.

Este repositório é a API em **Python 3.13 + FastAPI**. O front (Next.js 16) fica em
`../assessoria-ia-front` e já tem todas as telas prontas, funcionando contra uma API simulada.

## Leia antes de mexer

- `docs/ARCHITECTURE.md` (deste repo): arquitetura, direção das dependências, contratos, checklist de módulo novo.
- `docs/decisoes/`: **por que** o sistema é assim (uma decisão por arquivo). Antes de propor algo que contrarie uma delas (por exemplo, usar LangChain ou chamar um provedor direto), leia a decisão e diga qual estaria mudando. Decisão nova ou mudada vira um arquivo novo ali.
- `../assessoria-ia-front/docs/ARCHITECTURE.md`: os contratos de cada tela.
- `../assessoria-ia-front/src/lib/api/mock/`: a API simulada. **É a especificação viva do contrato.** Rotas, formatos, códigos de erro e regras que a API real precisa reproduzir estão ali. Os tipos e schemas zod ficam em `../assessoria-ia-front/src/features/<feature>/types.ts`.
- `../assessoria-ia-front/src/lib/permissions.ts` espelha `src/assessoria/shared/domain/permissions.py`. Mudou um, muda o outro.

## Arquitetura (resumo; detalhes no docs/ARCHITECTURE.md)

Hexagonal **por módulo**, em `src/assessoria/modules/<modulo>/`:

```
domain/            entidades e regras puras (dataclasses), sem framework
application/       serviço com os casos de uso + ports.py (Protocols)
adapters/inbound/http/   rotas FastAPI e schemas Pydantic (CamelModel)
adapters/outbound/       SQLAlchemy, SDKs, segurança: implementam as portas
```

Regras que não se quebram:

- `domain` e `application` nunca importam FastAPI, SQLAlchemy, Pydantic nem SDK de provedor.
- `container.py` é o único lugar que conhece as duas pontas (raiz de composição).
- Porta só nasce quando existe uma segunda implementação real ou um teste que precisa dela. Nada de abstração especulativa.
- Transação pela `UnitOfWork`: sem `commit()`, nada é gravado.
- Erros de negócio são `DomainError` (`InvalidInput`, `NotAuthenticated`, `Forbidden`, `NotFound`, `Conflict`) com um `code` estável. Viram `{code, message, details}` com mensagem em português.
- **Multiempresa:** toda consulta filtra por `company_id` do `Actor`. Registro de outra empresa responde `404` (não `403`), para não revelar que existe.

Contratos HTTP: JSON em camelCase, datas em UTC com `Z`, sessão no cookie httpOnly
`assessoria_session` (o banco guarda só o SHA-256 do token). O front chama `/api/*` e o Next
reescreve para esta API sem o prefixo, então não há CORS.

## Estado atual

- Pronto: `modules/identity` (login, sessão, primeiro acesso, equipe), seed da Aurora, migração `0001_identidade`.
- Pronto (fatia 1): `modules/conversations` (caixa da equipe, transbordo, chat do site via `/widget`) e a base de privacidade em `shared/` (redator, cifra, índice cego, auditoria, filtro de logs), migração `0002_conversas_e_privacidade`.
- Pronto (fatia 2): `modules/agents` (Recepção e Assistentes, rascunho e publicação, simulador, grafo no LangGraph) e `modules/ai` (OpenAI, Gemini e Anthropic atrás de `LLMProvider`, `ModelGateway` com reserva e orçamento, registro em `llm_usage`, tela de uso e custo, cotação do dólar do dia pela PTAX do Banco Central), migrações `0003_agentes_e_ia` e `0004_cotacao_do_dolar`. As conversas do widget já são respondidas pelos agentes publicados.
- Pronto (fatia 3): `modules/knowledge` (bases, documentos com versão e validade, leitura de PDF, imagem e TXT, trechos com pgvector, busca para os assistentes com fontes citadas) e `modules/reports` (Painel); `modules/channels` só com a leitura do estado. Migração `0005_conhecimento_e_painel`.
- Pronto (fatia 4, parte 1): `modules/channels` com o Telegram de verdade (token cifrado, leitura por
  `getUpdates` em segundo plano, respostas do bot e da equipe saindo pelo Telegram, eventos sem conteúdo).
  Migração `0006_canais_telegram`.
- Pronto (fatia 4, parte 2): WhatsApp pelo Sandbox do Twilio (credenciais cifradas, webhook assinado com
  resposta em segundo plano, envio pela API REST, aviso de entrega, túnel com `make tunnel`). Migração
  `0007_canais_whatsapp`.
- Pronto: avisos de transbordo (`GET /conversations/attention`: fila, aguardando resposta, transferida
  para você, sem texto), com número no menu, aviso na tela e notificação do navegador no front. Sem
  migração (decisão 0014).
- Pronto: observabilidade no Langfuse hospedado por nós (porta `Telemetry`, chamada pelo `ModelGateway`
  e pelo `AgentsService`), só com metadados, nunca texto (decisão 0015). Telemetria nativa do FastAPI
  desligada.
- Pronto: nenhuma foto, vídeo ou arquivo do cliente é lido, baixado, guardado ou mostrado (decisão 0017).
  Fica só tipo e tamanho (migração `0011_midia_restrita`), o histórico recebe um marcador fixo, a legenda é
  atendida como texto e o cliente recebe o aviso de segurança; no WhatsApp a mídia é apagada do Twilio.
- Pronto: áudio do cliente transcrito e descartado (decisão 0018): download com a credencial do canal, porta
  `MediaTranscriber` no `ModelGateway` (etapa Áudio, `gpt-transcribe` com reserva no Gemini), limite de 3 minutos,
  "Recebi seu áudio" quando demora, transcrição pelo `PiiRedactor` antes do agente; sem transcrição, pedido para
  escrever e o agente não responde. Migração `0012_audio_transcrito`. Ouvir o áudio e ver fotos e arquivos no
  painel ficam para a mídia guardada (pendência no `docs/ARCHITECTURE.md`).
- Próximos (fatias verticais, cada uma termina com o front ligado sem mock):
  2.1. Memória da conversa (seção abaixo e `docs/ARCHITECTURE.md`): avaliação (`make eval`), ordem do prompt,
     estado estruturado, teto de tokens com resumo, cliente que volta e estado no transbordo. Vem antes das
     integrações de estoque e carrinho. Feitos: passos 1 a 3 (estado em `conversation_states`, migração `0008`;
     regras de encaminhamento da Recepção, com o motivo `rule`; estado depois do histórico e cache do prefixo
     em qualquer provedor; custo com cache em `llm_usage`, migração `0010`; padrão rápido e econômico gravado
     na criação da empresa, migração `0009`, decisão 0016).
  4. resto: limite de tentativas no login
  5. `privacy`: exportar e anonimizar os dados de um cliente, retenção (decisões jurídicas pendentes)
- A camada de privacidade (LGPD, abaixo) nasce na fatia 1 e acompanha todas as outras.

## Privacidade e LGPD

O AssessorIA trata dados pessoais de **clientes das empresas** (nome, telefone, id do Telegram,
e-mail, e o que vier escrito nas mensagens: CPF, endereço, número de pedido, às vezes dado de
saúde ou financeiro). Juridicamente, a empresa cliente é a **controladora** e a AssessorIA é a
**operadora**. Os provedores de IA são suboperadores, e alguns ficam fora do Brasil.
Toda decisão de produto aqui precisa respeitar isso. As regras técnicas abaixo são obrigatórias
em código novo; o que for decisão jurídica fica marcado como pendente para validar com quem
cuida do jurídico, e não deve ser inventado.

### Privacidade (portas em `shared/domain/privacy.py`, adaptadores em `shared/infrastructure/privacy/`; exportar e anonimizar vão para `modules/privacy`)

Portas:

| Porta | Faz | Adaptador inicial |
|---|---|---|
| `PiiRedactor` | acha e troca dados pessoais por marcadores (`[CPF_1]`, `[TELEFONE_1]`, `[EMAIL_1]`, `[CARTAO_1]`, `[CNPJ_1]`, `[PEDIDO_1]`) e devolve o mapa para desfazer | regex com validação de dígito verificador (CPF, CNPJ, Luhn para cartão); pedido só com a palavra "pedido" antes |
| `FieldCipher` | cifra e decifra campos sensíveis em repouso | AES-256-GCM com chave da variável de ambiente; troca por KMS depois sem mexer no domínio |
| `BlindIndex` | permite buscar por telefone ou e-mail sem guardar em claro | HMAC-SHA256 com chave própria, separada da chave de cifra |
| `AuditLog` | registra quem acessou ou exportou dado pessoal | tabela só de inserção (`audit_events`) |
| `Telemetry` | linha do tempo e custo de cada atendimento no Langfuse, **só metadados** | Langfuse hospedado por nós; `NoTelemetry` sem as variáveis `LANGFUSE_*` |

Regras:

1. **Minimização.** Guarde só o que o atendimento precisa. Identificador do cliente no canal (telefone, chat id) fica cifrado (`FieldCipher`) e com índice cego (`BlindIndex`) para achar a conversa.
2. **Nada de dado pessoal indo para modelo sem necessidade.** Todo texto que vai para um `LLMProvider` passa antes pelo `PiiRedactor`. Se o assistente precisar devolver o dado (ex.: confirmar o CPF), os marcadores são desfeitos **depois** da resposta, dentro da nossa API. O registro em `llm_usage` nunca guarda o texto, só metadados.
3. **Logs limpos.** Nenhum log, exceção ou métrica carrega conteúdo de mensagem, telefone, e-mail, token ou chave. Use um filtro de logging que aplica o `PiiRedactor` como segunda barreira, mas não confie nele: não logue payload.
4. **Mensagens em repouso.** O texto original fica cifrado no banco. A tela de Conversas recebe o texto decifrado apenas para quem tem permissão de ver aquela conversa (funcionário só as que assumiu; gerente e admin, todas da empresa).
5. **Auditoria.** Abrir uma conversa, exportar dados de um cliente e apagar dados geram um `AuditLog` com quem, quando, empresa, cliente e motivo. O log de auditoria nunca guarda o conteúdo.
6. **Direitos do titular (art. 18).** Casos de uso para a empresa atender um pedido do cliente final: **exportar** tudo de um cliente (JSON) e **anonimizar** (apaga identificadores e conteúdo, mantém números agregados para o Painel). Só admin, sempre auditado.
7. **Retenção.** Cada empresa tem um prazo de guarda das conversas (padrão sugerido 180 dias, configurável). Um job anonimiza o que passou do prazo. O prazo padrão é pendência jurídica.
8. **Transparência.** Na primeira mensagem de um cliente em cada canal, o agente envia um aviso curto de privacidade, com texto configurável pela empresa, e o envio fica registrado. O texto é pendência jurídica.
9. **Transferência internacional.** Cada chamada de modelo registra provedor e região em `llm_usage`, para a empresa saber para onde o dado foi. A tela de IA já mostra os provedores; a escolha de provedor é da empresa.
10. **Conhecimento.** Documento enviado à base passa pelo `PiiRedactor` antes de virar trecho e embedding. Decisão da fatia 3: **CPF e cartão são sempre redigidos** (nunca viram trecho, nunca vão a modelo); telefone, e-mail e CNPJ ficam, porque costumam ser o contato da própria empresa. Com qualquer dado pessoal, o documento sai com `piiWarning` para o front avisar. Arquivo e trechos ficam cifrados.
11. **Segredos.** Chaves de provedor de IA, tokens de bot e credenciais do Twilio ficam cifrados (`FieldCipher`) e nunca voltam inteiros para o front (só os 4 últimos caracteres).
12. **Testes de privacidade são obrigatórios:** redator com casos reais e falsos positivos (CPF inválido não é CPF), cifra e índice cego, garantia de que o fake do `LLMProvider` nunca recebe dado pessoal, e de que logs capturados não têm o conteúdo.

## Memória da conversa

**Prioridade: o agente nunca perde o contexto da conversa com o cliente.** Nenhuma otimização de
custo (economia de tokens, cache, modelo mais barato, compactação) pode violar esta seção. Se houver
conflito, a memória vence e o conflito vai para o `docs/ARCHITECTURE.md` (seção "Memória da conversa"). A implementação é a fatia 2.1.

Regras:

1. **A conversa completa fica sempre no banco.** Compactar muda só o que é enviado ao modelo. A equipe sempre vê a conversa inteira.
2. **Estado estruturado da conversa**, persistido e no estado do LangGraph: assunto atual, produto e variações, pedido (mascarado), carrinho, ações prometidas ou feitas e correções do cliente (o valor novo substitui o antigo). Vai em toda chamada de recepção e de assistente e **nunca é resumido**.
3. **O histórico vai completo até um teto de tokens por etapa** (configurável). Só acima do teto as mensagens mais antigas viram resumo, e as recentes continuam completas. **Nunca compactar por número de mensagens.**
4. **O resumo é gerado a partir do texto já passado pelo `PiiRedactor`** e nunca contém dado pessoal.
5. **Ordem do prompt:** instruções fixas (regras de conduta e instrução da etapa), histórico, estado, contexto (trechos da base), mensagem nova. O estado muda quase toda mensagem e vem **depois** do histórico, para não invalidar o prefixo em cache (instruções e histórico) em nenhum provedor.
6. **A recepção recebe estado, resumo e últimas mensagens**, para entender continuações como "e no azul?".
7. **Cliente que volta**, reconhecido pelo índice cego do identificador do canal, recebe o estado e o resumo da última conversa, dentro do prazo de retenção da empresa.
8. **Ao passar para a equipe, o estado (incluindo o carrinho) vai junto**, para a pessoa não perguntar tudo de novo.
9. **Mudou prompt, modelo, teto ou compactação: rodar `make eval`** antes de considerar pronto (casos obrigatórios no `docs/ARCHITECTURE.md`). Mudou o texto de um prompt: rodar também `make prompts-lock` e commitar o `prompts.lock` junto (decisão 0022); nunca edite o arquivo à mão.

## Comandos

```bash
make install        # uv sync
make db             # Postgres com pgvector no Docker
make db-roles       # usuário da API (sem CREATE/DROP/ALTER) e usuário das migrações num banco que já existe
make migrate        # alembic upgrade head
make seed           # Aurora e pessoas de demonstração
make dev            # API em http://localhost:8000 (docs em /docs)
make tunnel         # túnel público (cloudflared) para o webhook do WhatsApp; make tunnel-url mostra a URL
make observability  # Langfuse local em http://localhost:3001 (admin@assessoria.local / assessoria-dev)
make test           # pytest com cobertura (falha abaixo de 90%)
make test-unit      # só os unitários, mínimo de 90%: o portão do PR
make check          # lint, mypy estrito e todos os testes (o que o CI roda)
make eval           # memória da conversa e intenções pelo atendimento inteiro; falha se algum caso piorar (job próprio no CI)
make prompts-lock   # atualiza o prompts.lock depois de mudar um molde de prompt de propósito
make audit          # vulnerabilidades nas dependências do uv.lock (pip-audit, o mesmo do job `dependencias`)
make fuzz           # Schemathesis contra uma API descartável (porta 8001), autenticado; falha em qualquer 500 (fora do CI)
```

Migração nova: `uv run alembic revision --autogenerate -m "..."`, revise o arquivo gerado e
tire dele qualquer import da aplicação.

Linha de base do `make eval` (`tests/evals/baseline.json`): use `EVAL_UPDATE_BASELINE=1 make eval` **só quando
o resultado mostrar "melhorou"**, para tirar da lista o que passou a passar. **Nunca para silenciar um
"PIOROU"**: caso que piorou se corrige no código. Falha nova esperada (caso que depende de um passo futuro)
entra na linha de base à mão, com o motivo.

## Padrões do time

- Cobertura mínima de **90% só com os testes unitários** (`tests/unit`): é o portão do PR no CI. Código novo
  precisa de teste unitário; teste de API ou de Postgres não conta para esse mínimo. Com todos os testes,
  o mínimo também é 90%. Ruff e mypy estrito precisam passar.
- Mudanças entram por PR; o CI (`.github/workflows/ci.yml`) precisa passar em todos os jobs (qualidade, dependências
  com pip-audit, imagem Docker com scan do Trivy, testes e cobertura, e memória da conversa com o `make eval`).
- **Nunca adicione ou atualize uma action sem o SHA completo do commit**, com a versão em comentário
  (`uses: dono/action@<sha40> # vX.Y.Z`), inclusive as oficiais. SHA tirado da tag oficial (tag anotada resolvida até o
  commit), nunca inventado ou copiado. `permissions` mínimas: `contents: read` no topo, o resto só no job que precisa.
- Vulnerabilidade apontada pelo pip-audit ou pelo Trivy se corrige atualizando. Exceção só no `.pip-audit-ignore` ou no
  `.trivyignore`, **com motivo e data de revisão**; nunca desligue o passo nem afrouxe a severidade para passar.
- Testes: casos de uso com fakes em memória (`tests/fakes.py`) em `tests/unit`, contrato HTTP em `tests/api`, SQL real em `tests/integration` (só roda com `TEST_DATABASE_URL`).
- Textos para o usuário (mensagens de erro, avisos) em português simples, como as telas do front.
- Antes de implementar uma fatia, apresente um plano curto (tabelas, rotas, portas, testes) e espere aprovação.
- Não faça commit nem push sem pedido explícito. Nunca commite `.env`.
- Ao terminar, atualize `docs/ARCHITECTURE.md` (rotas atendidas, regras novas, pendências) e registre em `docs/decisoes/` as decisões tomadas na fatia.
