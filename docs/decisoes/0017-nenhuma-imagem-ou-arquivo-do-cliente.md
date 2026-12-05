# 0017. Nenhuma imagem ou arquivo do cliente é lido, baixado, guardado ou mostrado

- Estado: Aceita
- Data: 2026-12-05

## Contexto

Pelo Telegram e pelo WhatsApp, o cliente pode mandar foto, vídeo, documento ou qualquer arquivo.
Muitas vezes é exatamente o que não se quer receber: foto do RG, do CPF ou da CNH, comprovante com
endereço, receita médica. **Não dá para saber o que é sem abrir o arquivo**, e abrir já é tratar o
dado pessoal (baixar, guardar, mandar para um modelo ler).

Até aqui, mensagem sem texto recebia "só consigo ler texto". No Telegram, a legenda da foto (o campo
`caption`) era descartada junto. No WhatsApp, a mídia ficava guardada na conta do Twilio sem
ninguém saber.

## Decisão

Por enquanto, **nenhuma imagem ou arquivo enviado pelo cliente é lido, baixado, guardado ou
mostrado**. Áudio é a exceção prevista: será aceito e transcrito (plano à parte; até lá, áudio
recebe o pedido de texto, como antes).

- Telegram e WhatsApp não baixam a mídia. Fica só o **tipo** (imagem, vídeo ou documento), o
  **tamanho** quando o canal informa (o Telegram informa; o webhook do Twilio não) e o horário.
  Nome do arquivo, `file_id`, endereço da mídia e conteúdo são ignorados na leitura.
- A mensagem entra no histórico como um **marcador fixo**: "[o cliente enviou uma imagem, que não é
  lida por segurança]" (vídeo e arquivo têm o deles). O agente vê o marcador, nunca o arquivo.
- O cliente recebe sempre o aviso: "Por segurança, não recebemos fotos nem arquivos por aqui, e
  nunca envie documentos pessoais. Pode escrever ou mandar um áudio com a sua dúvida?". É uma
  mensagem fixa (sem modelo, sem custo), enviada **mesmo com a conversa na equipe**, porque a
  pessoa também não vê o arquivo.
- A **legenda** é atendida como uma mensagem comum (redigida, com memória, pelo agente ou pela
  equipe), e o aviso vai logo depois da resposta. No WhatsApp, um `Body` que é só um nome de
  arquivo (`RG_joana.pdf`) não vira legenda: o Twilio não documenta mandar o nome, mas, se mandar,
  ele não vai ao modelo.
- WhatsApp: depois de registrar, a mídia é **apagada da conta do Twilio** pela API (inclusive áudio).
  Se falhar, a tela de Canais mostra o evento `media_not_deleted` para alguém apagar à mão; o
  atendimento segue.
- Nenhum nome de arquivo, endereço de mídia ou conteúdo vai para log, evento, `llm_usage` ou Langfuse.
- Na tela de Conversas, a mensagem aparece como "Imagem restrita" ou "Arquivo restrito", com um
  cadeado e a explicação ao passar o mouse. Sem miniatura, link nem nome de arquivo.

## Consequências

- Ganha: o risco de guardar ou mandar a um provedor de IA a foto de um documento pessoal some.
  Minimização (LGPD, art. 6º, III) sem depender de adivinhar o que é o arquivo.
- Ganha: a legenda, que antes se perdia no Telegram, agora é respondida.
- Perde: casos legítimos ficam sem solução pelo canal (foto do produto com defeito, comprovante de
  pagamento). O cliente é orientado a escrever; a equipe pode pedir por outro meio.
- Perde: o aviso fala em áudio antes de o áudio ser atendido. Até a transcrição existir, quem mandar
  áudio recebe "só consigo ler texto". Decidir se o aviso muda até lá.
- A apagada no Twilio pode falhar (rede, credencial trocada): a mídia fica lá até alguém apagar. O
  evento na tela de Canais é o que avisa.

## Quando rever

Quando houver um caso de uso que precise do arquivo (foto de produto com defeito, por exemplo). Aí
tratar imagens e arquivos exige, no mínimo: ler o texto do arquivo (OCR) e passar pelo `PiiRedactor`
antes de qualquer modelo; guardar cifrado **fora do banco** (armazenamento de objetos com chave por
empresa); prazo de retenção curto e próprio; e mostrar à equipe só por **link temporário**, com
auditoria de quem abriu. Ver a pendência no `docs/ARCHITECTURE.md`.
