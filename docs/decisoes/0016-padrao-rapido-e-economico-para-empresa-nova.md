# 0016. Padrão rápido e econômico para empresa nova; a tela de IA decide

- Estado: Aceita (substitui em parte a 0010: as etapas padrão)
- Data: 2026-12-05

## Contexto

A 0010 pôs Recepção e Assistentes no Claude Opus 5.5 (o melhor e o mais caro). A tela de IA do front
recomenda outra coisa: para a Recepção, "um modelo rápido e barato costuma bastar", e o nível
"Rápido e econômico" aparece primeiro. Uma empresa nova que ainda não abriu a tela pagava o modelo
mais caro sem ter escolhido.

Até esta decisão, `DEFAULT_STAGES` não era gravado no cadastro da empresa: valia, a cada chamada, para
a etapa que a empresa **nunca salvou** (`stages.get(stage) or catalog.default_stage`). Mudar o padrão
mudava o modelo dessas empresas sem ninguém escolher.

## Decisão

- A escolha na tela de IA sempre vence. Nenhuma escolha salva muda.
- **O padrão é gravado na criação da empresa** (`record_default_stages`, no módulo de IA, chamada por
  quem cria a empresa; hoje, o seed). Depois disso, a escolha só muda quando alguém salvar na tela:
  mudar `DEFAULT_STAGES` vale só para empresas criadas depois.
- A migração `0009` grava os modelos efetivos das empresas que já existiam e nunca salvaram uma
  etapa (a Aurora), escritos na própria migração. Etapa já salva não muda.
- Padrão para a etapa que a empresa ainda não escolheu:
  - Recepção e Assistentes: `claude-haiku-5-5`, com `gpt-5.4-mini` de reserva (outro provedor, para
    a queda de um não parar o atendimento);
  - leitura de imagens e vetores de busca: sem mudança (`claude-opus-5-5` e `text-embedding-3-small`).
- A revisão das respostas e a junta de vários assuntos são chamadas da etapa **Assistentes** e usam o
  mesmo modelo. Não ganham etapa própria agora.
- O cache do começo do pedido vale para qualquer provedor que a empresa escolher, inclusive na
  Recepção: Anthropic com `cache_control`, OpenAI com `prompt_cache_key` (o cache dela é automático
  pelo prefixo; a chave só agrupa as chamadas), Gemini com o cache implícito.

## Consequências

- Ganha: custo por conversa bem menor para quem não escolheu (Haiku custa US$ 0,10/0,50 por milhão
  contra US$ 4/20 do Opus) e o padrão do backend fica igual ao que a tela recomenda.
- Perde: a qualidade das respostas fica abaixo do Opus para quem não escolheu. A revisão, que usa o
  mesmo modelo dos Assistentes, também fica no modelo pequeno.
- Com o padrão gravado, a escolha de cada empresa fica explícita no banco, e numa futura troca de
  padrão nenhuma empresa existente muda de modelo sem ninguém escolher. O `ModelGateway` continua
  caindo no padrão do código se faltar a linha, só como rede de segurança.
- O rebaixamento por orçamento (`on_limit = downgrade`) não tem efeito no padrão: o Haiku já é o mais
  barato da etapa. `GET /ai/config` indica isso por etapa (`atCheapest`), e a tela avisa que só o
  alerta vale.

## Quando rever

- Se o `make eval-real` mostrar que o modelo pequeno erra a escolha de assunto ou a memória da
  conversa (produto, correção) mais que o aceitável.
- Se um cliente precisar de revisão ou junta num modelo diferente do dos Assistentes: criar etapas
  próprias (`review`, `compose`) na tela de IA.
