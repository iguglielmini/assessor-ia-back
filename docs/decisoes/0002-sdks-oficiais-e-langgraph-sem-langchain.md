# 0002. SDKs oficiais dos provedores e LangGraph só para orquestrar, sem LangChain

- Estado: Aceita
- Data: 2026-12-01

## Contexto

O atendimento tem uma Recepção (roteador) que escolhe um ou mais assistentes especialistas, que
respondem em paralelo com base nos documentos da empresa. Para isso, o caminho mais comum é usar o
LangChain para tudo: cliente de modelo (`ChatOpenAI`, `ChatAnthropic`), prompts, `VectorStore` e
`Retriever`.

Mas o produto tem exigências que as peças genéricas não conhecem:

- todo texto passa pelo redator de dados pessoais antes do modelo (LGPD);
- cada chamada registra tokens, custo em reais, região, conversa e agente;
- modelo reserva quando o principal falha e troca para o mais barato quando o orçamento estoura;
- a busca nunca traz base interna, documento vencido, desativado, versão antiga ou de outra empresa;
- testes sem rede, com a garantia de que nenhum dado pessoal chega a um modelo.

## Decisão

- **LangGraph** orquestra o atendimento: `router` → `Send` para cada especialista escolhido (em
  paralelo) → `guard` (junta as respostas e aplica as regras de transbordo). Fica em
  `modules/agents/adapters/outbound/langgraph_runtime.py`.
- O que cada nó faz fica no **`Playbook`** (camada de aplicação, sem framework): prompts, leitura da
  saída estruturada e regras de transbordo. O grafo só liga as etapas.
- Chamadas de modelo usam os **SDKs oficiais** (`anthropic`, `openai`, `google-genai`) atrás da porta
  `LLMProvider`, sempre pelo `ModelGateway` (decisão 0003).
- A busca nos documentos é uma consulta nossa no pgvector (decisão 0004).
- **Não usamos LangChain** no nosso código. O `langchain-core` aparece instalado só porque o
  LangGraph depende dele.

## Consequências

- Ganha: privacidade, custo, reserva, orçamento e filtros de busca num ponto só, sem contornar
  abstrações de terceiros. As regras do atendimento são testadas sem LangGraph e sem rede.
- Perde:
  - mais código nosso nos adaptadores de provedor (cerca de 350 linhas), que precisa acompanhar
    mudanças dos SDKs (os testes com clientes falsos pegam a maior parte);
  - um provedor novo dá mais trabalho do que trocar uma linha do LangChain;
  - quem chega esperando o padrão LangChain estranha no começo.
- Skills e exemplos genéricos de "LangChain RAG" ensinam um caminho que este projeto não segue.

## Quando rever

- Se o produto precisar de muitos provedores ou de modelos locais: dá para usar um cliente do
  LangChain **dentro** de um adaptador do `LLMProvider`, sem mudar o resto.
- Se os assistentes passarem a usar muitas ferramentas (consultar pedido, gerar etiqueta): elas
  entram como nós do LangGraph, que já está no projeto.
