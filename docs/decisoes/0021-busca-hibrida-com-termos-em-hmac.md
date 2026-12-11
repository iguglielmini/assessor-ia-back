# 0021. Busca híbrida: vetor e palavra-chave com termos em HMAC, juntos por RRF

- Estado: Aceita
- Data: 2026-12-11

## Contexto

A busca nos documentos era só por vetor (decisão 0004). Vetor acerta o sentido, mas erra termo exato:
código de produto, número, tamanho, sigla, nome de modelo. Com o catálogo de produtos chegando, isso
pesa. A busca por palavra-chave do Postgres (`tsvector`) resolveria, mas precisa das palavras em claro,
e o texto dos trechos é cifrado em repouso (decisão 0005): um índice de palavras legível revelaria o
conteúdo, inclusive telefone e e-mail, que não são redigidos dos documentos.

Opções avaliadas: `tsvector` em claro (simples, mas revela o texto); palavra-chave só na aplicação,
sobre os candidatos do vetor (sem migração, mas não acha o termo que o vetor deixou de fora, que é o
caso a resolver); e um índice próprio de termos em HMAC.

## Decisão

- Cada trecho guarda seus termos normalizados como **HMAC por empresa** (`document_chunk_terms`), com a
  frequência, e o total de termos do trecho (`term_count`). A mesma palavra em duas empresas vira
  códigos diferentes.
- A pergunta passa pela mesma normalização e pelo mesmo HMAC. O Postgres filtra os trechos válidos (os
  mesmos filtros da busca por vetor) que têm algum termo da pergunta; a nota é **BM25**, calculada na
  aplicação.
- Vetor e palavra-chave trazem até 20 candidatos cada, e se juntam por **RRF** (k = 60). Sem modelo de
  embeddings, a palavra-chave responde sozinha.
- Trechos gravados antes são indexados pela API ao subir, em lotes.

## Consequências

- Ganha: termo exato passa a ser achado; nada legível a mais no banco; a busca não fica vazia quando o
  provedor de embeddings cai.
- Perde: mais uma tabela, que cresce com o volume de documentos (um registro por termo distinto de cada
  trecho); três consultas por busca em vez de uma.
- Sem stemming de verdade: só minúsculas, acento e plural simples. "Trocar" e "troca" não se encontram
  pela palavra-chave (o vetor cobre).
- O HMAC é determinístico: quem tiver a chave do índice cego e o banco consegue testar palavras
  candidatas. É o mesmo risco do índice cego de e-mail e telefone; a chave fica separada da de cifra.

## Quando rever

Se o volume de termos pesar (mover para um índice dedicado), se o português pedir stemming melhor (um
radicalizador como o RSLP nos dois lados) ou se um reranker entrar depois da fusão.
