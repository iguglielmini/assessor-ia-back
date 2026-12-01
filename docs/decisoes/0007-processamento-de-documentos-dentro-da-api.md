# 0007. Processamento de documentos em segundo plano dentro da API

- Estado: Aceita
- Data: 2026-12-01

## Contexto

Ler um documento leva de segundos a minutos (PDF longo, leitura de imagem pelo modelo, vetores de
busca). A tela mostra o progresso e não pode travar o envio. O caminho clássico é um worker separado
com fila (Celery, arq, RQ), o que exige Redis e mais um processo para subir e monitorar.

## Decisão

- Uma fila **dentro da própria API** (`InProcessQueue`), com no máximo 2 documentos ao mesmo tempo,
  atrás da porta `ProcessingQueue`.
- Cada etapa (`received → extracting → chunking → embedding → done`, ou `failed` com a mensagem)
  fica **gravada no banco** antes de começar.
- Ao subir, a API **retoma** o que ficou no meio (`KnowledgeService.resume`).

## Consequências

- Ganha: nada a mais para subir em desenvolvimento nem no primeiro deploy; o processamento resiste a
  reinício, porque o estado está no banco.
- Perde: com **mais de uma réplica** da API, duas réplicas podem retomar o mesmo documento ao subir;
  o processamento disputa CPU com as requisições.

## Quando rever

Antes de rodar mais de uma réplica, ou se o volume de documentos crescer: trocar o `InProcessQueue`
por um worker com fila (por exemplo, arq com Redis) implementando a mesma porta. As regras do
processamento não mudam.
