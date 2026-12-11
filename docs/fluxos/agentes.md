# Fluxo dos agentes: criar, editar, colocar no ar e versões

Levantado em 11/12/2026, a partir do código (`modules/agents` no backend e `src/features/agents` no
front). A primeira parte descreve o fluxo que já existia; a segunda, as lacunas e o desenho, que está
**implementado no backend e no front** (decisão 0022).

## Hoje

```mermaid
flowchart TD
    A["Criar ou editar<br/>(Recepção ou assistente)"] --> B["Rascunho no banco<br/>estado: novo ou alterado"]
    B --> S["Simulador<br/>testa o rascunho"]
    B --> C{"Colocar no ar<br/>há agente ativo?"}
    C -- "não" --> E["Erro: no_active_agents"]
    C -- "sim" --> D["Publicação versão N<br/>foto imutável do conjunto"]
    D --> F["Atendimento real<br/>usa só a última versão"]
    D --> S2["Simulador<br/>testa o que está no ar"]
    F --> G["agent_runs grava a versão<br/>resposta mostra 'Trocas v3'"]

    X1["Excluir agente"]:::falta
    X2["Descartar rascunho"]:::falta
    X3["Histórico, comparar e restaurar"]:::falta
    A -.-> X1
    B -.-> X2
    D -.-> X3

    classDef falta stroke-dasharray: 5 5,stroke:#A32D2D,color:#A32D2D
```

Em tracejado, o que **não existe** hoje.

### Estados de cada bloco

Cada bloco (a Recepção e cada assistente) é comparado com a última publicação:

```mermaid
stateDiagram-v2
    [*] --> Novo: criado e nunca publicado
    Novo --> Publicado: colocar no ar
    Publicado --> Alterado: editado
    Alterado --> Publicado: colocar no ar
    Alterado --> Alterado: editado de novo
```

O estado é calculado comparando o rascunho com a foto publicada (`state_of`): igual é `published`,
diferente é `changed`, ausente é `new`. A barra do painel conta os blocos fora de `published` e só
libera "Colocar no ar" quando há mudança.

### Onde fica cada coisa

| Dado | Tabela | Observação |
|---|---|---|
| Rascunho da Recepção | `agent_router_drafts` | uma linha por empresa |
| Rascunho de cada assistente | `agent_specialists` | uma linha por assistente; o campo `active` desativa |
| Publicações | `agent_publications` | chave (empresa, versão); foto em JSON com a Recepção e todos os assistentes; nunca é alterada |
| Execuções | `agent_runs` | versão que respondeu, intenções, resultado, sem texto |

A configuração é texto da empresa (não dado de cliente) e fica em JSON comum, sem cifra.

### Regras

- Só administrador e gerente configuram e colocam no ar (`agents:manage`); todos usam o simulador (`agents:test`).
- Nome de assistente é único na empresa, sem diferenciar maiúsculas (`409 agent_exists`).
- Base interna nunca vai para um assistente (`422 internal_base`); base apagada também não (`422 base_not_found`).
- Colocar no ar publica **o conjunto inteiro** de uma vez, e exige pelo menos um assistente ativo (`422 no_active_agents`).
- A versão é sequencial por empresa (1, 2, 3...).
- O atendimento real usa **só a última publicação**, e dentro dela só os assistentes ativos. Sem nenhuma publicação, a conversa vai para a equipe ("Nenhum agente no ar").
- O simulador roda o mesmo grafo do atendimento, no rascunho ou no que está no ar.

## Lacunas e o desenho (implementado)

| Ação | Rota |
|---|---|
| Excluir assistente | `DELETE /agents/specialists/{id}` |
| Desfazer a remoção | `POST /agents/specialists/{id}/keep` |
| Descartar o rascunho | `POST /agents/discard` |
| Histórico | `GET /agents/versions` (versão, quem, quando, o que mudou, se é a atual) |
| Uma versão inteira | `GET /agents/versions/{n}` |
| Restaurar no rascunho | `POST /agents/versions/{n}/restore` |

Todas exigem `agents:manage`. O estado `removed` aparece nos assistentes marcados para sair, e o
front mostra o selo "Sai ao publicar".

**Na tela:** "Excluir assistente" fica na tela do assistente (e "Manter assistente" no aviso de quem
vai sair). "Descartar mudanças" e "Histórico" ficam na barra de publicação da tela de Agentes. O
histórico fica em `/agentes/versoes`.

### 1. Excluir assistente

Hoje só dá para desativar, e o assistente desativado fica na lista para sempre.

**Proposta:** excluir marca o assistente como "será removido" no rascunho. Ele aparece com o selo "Sai ao publicar",
conta como mudança pendente e sai de fato na próxima publicação, como qualquer outra edição. Até lá, o
atendimento segue com a versão no ar. As publicações antigas e o histórico das conversas continuam com
o nome dele.

- Não é possível excluir o único assistente ativo (mesma regra da publicação).
- Antes de publicar, a exclusão pode ser desfeita.

### 2. Descartar rascunho

Hoje, quem editou e se arrependeu precisa desfazer à mão.

**Proposta:** "Descartar alterações" copia a última publicação de volta para os rascunhos (Recepção e
assistentes). Assistente criado depois da última publicação é removido. Sem publicação nenhuma, não há
para onde voltar e a ação fica indisponível.

### 3. Histórico, comparar e restaurar

As fotos já são gravadas, mas não há rota na API nem tela.

**Proposta:**
- **Listar:** versão, quem publicou, quando e um resumo do que mudou em relação à anterior.
- **Comparar:** ao abrir uma versão, cada bloco (Recepção e cada assistente) mostra se está igual,
  diferente ou fora da versão que está no ar.
- **Restaurar:** a versão escolhida é carregada **no rascunho**; a pessoa testa no simulador e coloca
  no ar normalmente, o que gera uma versão nova com o conteúdo antigo. O histórico nunca é reescrito.
  Assistente que existia na versão restaurada e foi excluído volta como assistente do rascunho.

```mermaid
flowchart LR
    H["Histórico de versões"] --> R["Restaurar versão 3"]
    R --> B["Rascunho com o conteúdo da v3"]
    B --> S["Simulador"]
    B --> P["Colocar no ar"]
    P --> V["Publicação versão 8<br/>(conteúdo da v3)"]
```

### 4. Versão dos moldes de prompt

O texto fixo de cada etapa (busca, Recepção, assistente, junta, revisão) é código do AssessorIA, igual
para todas as empresas. Ele ganha uma versão calculada pelo texto e pelo schema de saída, travada no
`prompts.lock` (teste falha se o prompt mudar sem atualizar o arquivo). Cada chamada ao modelo grava as
duas marcas: **versão do molde** e **versão da configuração** da empresa, no `llm_usage` e no
`agent_runs`. Assim, qualquer mudança de comportamento é ligada a uma mudança no código ou a uma
publicação da empresa.

## Riscos conhecidos

- **Edição simultânea:** dois gerentes editando o mesmo assistente: vale quem salvar por último, sem
  aviso. Aceito no MVP.
- **Publicação simultânea:** duas pessoas clicando em "Colocar no ar" ao mesmo tempo podem disputar o
  mesmo número de versão. A chave (empresa, versão) impede a duplicata: a segunda falha, hoje com erro
  genérico em vez de uma mensagem clara.
