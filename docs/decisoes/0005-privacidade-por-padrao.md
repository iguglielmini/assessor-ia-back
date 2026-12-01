# 0005. Privacidade por padrão: redigir antes do modelo e cifrar em repouso

- Estado: Aceita
- Data: 2026-11-30

## Contexto

O AssessorIA trata dados pessoais de clientes das empresas (nome, telefone, CPF, cartão, o que vier
nas mensagens). A empresa cliente é a controladora; nós somos a operadora; os provedores de IA são
suboperadores, alguns fora do Brasil. As regras completas estão no `CLAUDE.md` (Privacidade e LGPD).

## Decisão

- **Antes do modelo:** todo texto passa pelo `PiiRedactor` (CPF, CNPJ e cartão com dígito
  verificador; telefone brasileiro; e-mail). O modelo recebe marcadores (`[CPF_1]`) e a API desfaz
  os marcadores na resposta.
- **Em repouso:** AES-256-GCM (`FieldCipher`) com o contexto `tabela.coluna:id` como dado associado:
  um valor cifrado copiado para outra linha não decifra. Vale para mensagens, contatos, notas, chaves
  de provedor e documentos.
- **Busca sem guardar em claro:** índice cego (HMAC-SHA256, `BlindIndex`) com chave própria.
- **Chaves:** `FIELD_CIPHER_KEY` e `BLIND_INDEX_KEY`, diferentes entre si. Em produção a API não sobe
  sem elas.
- **Logs:** um filtro redige todo registro como segunda barreira (a regra continua sendo não logar
  conteúdo). Ele redige cada argumento no lugar, sem mudar a estrutura, porque o log de acesso do
  uvicorn depende dela.
- **Auditoria:** abrir conversa com texto gera registro, em tabela só de inserção (gatilho no banco).

## Consequências

- Ganha: um vazamento do banco ou dos logs não expõe o conteúdo; o provedor de IA não recebe CPF.
- Perde:
  - **trocar as chaves de cifra deixa ilegível o que já foi cifrado.** Em desenvolvimento, recrie o
    banco; em produção, a troca exige rotação de chaves (pendente);
  - não dá para buscar por texto das mensagens no banco;
  - o modelo nunca vê o dado real, então não pode validar um CPF, por exemplo.

## Quando rever

A rotação de chaves e o uso de um KMS (`FieldCipher` troca de adaptador sem mexer no domínio) são
pendências antes de produção. As decisões jurídicas (texto do aviso, retenção, exportar e anonimizar)
estão marcadas como pendentes e não foram inventadas no código.
