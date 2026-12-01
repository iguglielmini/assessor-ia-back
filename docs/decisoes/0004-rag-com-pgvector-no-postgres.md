# 0004. Busca nos documentos (RAG) com pgvector no próprio Postgres

- Estado: Aceita
- Data: 2026-12-01

## Contexto

Os assistentes respondem com base nos documentos da empresa. A busca precisa de vetores e, ao mesmo
tempo, de filtros de negócio que estão no banco relacional: empresa, bases do assistente, base
interna, validade, documento ativo, versão mais nova pronta. As opções eram um banco vetorial à parte
(Pinecone, Qdrant, Weaviate) ou a extensão pgvector no Postgres que já usamos.

## Decisão

- Vetores na tabela `document_chunks` (coluna `vector(1536)`, índice HNSW com distância de cosseno).
- Uma consulta SQL junta o vetor com os filtros de negócio (`SqlChunkRepository.search`).
- OpenAI e Gemini são pedidos com **1536 dimensões**, para caber na mesma coluna. Cada trecho guarda
  o modelo que gerou o vetor, e a busca só compara vetores do mesmo modelo. Trocar o modelo de
  embeddings na tela de IA lê todos os documentos de novo.
- Os 5 trechos mais próximos vão para o especialista, numerados. Ele devolve quais usou, e eles viram
  as fontes da resposta.

## Consequências

- Ganha: um banco só (backup, transação e LGPD num lugar), filtros e vetor na mesma consulta, sem
  sincronizar dois sistemas. A imagem `pgvector/pgvector` já vinha no Docker do projeto.
- Perde: com muitos milhões de trechos, um banco vetorial dedicado tende a escalar melhor. A dimensão
  fixa em 1536 limita os modelos de embeddings aos que aceitam essa dimensão.

## Quando rever

Se a busca ficar lenta com o volume real (medir antes), ou se um modelo de embeddings bem melhor só
existir em outra dimensão.
