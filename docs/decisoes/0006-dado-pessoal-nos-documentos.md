# 0006. CPF e cartão sempre redigidos nos documentos; contato da empresa fica

- Estado: Aceita
- Data: 2026-12-01

## Contexto

A regra 10 do `CLAUDE.md` mandava redigir todo dado pessoal dos documentos antes de virar trecho e
vetor de busca. Na prática, documentos de empresa trazem o **telefone e o e-mail da própria loja**.
Redigir tudo impediria o assistente de passar o contato, que é uma das perguntas mais comuns. Ao mesmo
tempo, CPF e número de cartão num documento quase sempre são de cliente e são os dados de maior risco.

## Decisão

Decidido pelo responsável do produto na fatia 3:

- **CPF e cartão são sempre redigidos** antes de virar trecho: nunca vão ao modelo de embeddings,
  nunca ficam guardados e nunca chegam a um assistente.
- **Telefone, e-mail e CNPJ ficam** nos trechos.
- Se o texto tiver **qualquer** dado pessoal, o documento sai com `piiWarning: true` para a tela
  avisar quem enviou.
- O arquivo original e os trechos ficam **cifrados** no banco de qualquer forma.

## Consequências

- Ganha: o assistente responde o contato da loja e o horário de atendimento; os dados de maior risco
  nunca saem.
- Perde: um telefone ou e-mail de **cliente** dentro de um documento chega ao modelo. O aviso na tela
  existe para a empresa revisar o documento.
- O campo `piiWarning` é um a mais no contrato; o front ainda não mostra o aviso.

## Quando rever

Se aparecerem documentos com dados de clientes com frequência (planilhas exportadas, por exemplo),
vale bloquear o envio ou redigir telefone e e-mail que não sejam os cadastrados como da empresa.
