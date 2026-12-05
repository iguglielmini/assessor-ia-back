# 0018. Áudio do cliente é transcrito e descartado; ouvir o áudio fica para a mídia guardada

- Estado: Aceita
- Data: 2026-12-05

## Contexto

No WhatsApp e no Telegram, muita gente prefere mandar áudio a escrever. Até aqui, áudio recebia "só
consigo ler texto", e o aviso de segurança das fotos (decisão 0017) já convidava a mandar áudio.

Um áudio tem o mesmo problema de uma foto: pode ter dado pessoal (CPF falado, endereço, saúde). A
diferença é que dá para tratá-lo como texto: transcrever, redigir a transcrição antes de qualquer modelo
e cifrar em repouso, exatamente como uma mensagem escrita. O áudio em si não precisa existir depois disso.

Guardar o áudio para a equipe ouvir exigiria o que a mídia guardada exige (armazenamento de objetos,
cifra por conversa, rota com permissão, auditoria, retenção e anonimização), e isso ainda não existe.

## Decisão

**O áudio é baixado, transcrito e descartado nesta fase.** Fica a transcrição, como texto da mensagem,
marcada como áudio, com a duração e o tamanho.

- Baixado com a credencial do canal (Telegram: `getFile`; Twilio: Basic Auth), só para a memória do
  processo, com limite de **3 minutos** (e de 8 MB, porque o Twilio não informa a duração no webhook).
  Acima do limite, quando o canal informa, nem é baixado.
- Transcrito pela nova porta `MediaTranscriber`, implementada pelo `ModelGateway` na etapa **Áudio**:
  modelo principal e reserva de outro provedor, cada tentativa no `llm_usage` com os segundos e o custo,
  nunca o texto. Padrão: `gpt-transcribe` (OpenAI, cobrado por minuto), reserva `gemini-3.5-flash-lite`
  (cobrado por token de áudio). A Anthropic não transcreve.
- Se a transcrição passa de 3 s, o cliente recebe "Recebi seu áudio, já te respondo". A transcrição
  roda na mesma fila de cada cliente do atendimento (leitura do Telegram por chat; trava por número no
  WhatsApp).
- A transcrição segue o caminho de uma mensagem escrita: `PiiRedactor` antes do agente (o CPF falado
  chega como `[CPF_1]`), texto cifrado no banco, memória da conversa.
- **Falha nos dois provedores, transcrição vazia, formato não aceito ou áudio longo demais:** fica um
  marcador no histórico, o cliente recebe um pedido para escrever (ou mandar um áudio mais curto) e **o
  agente não responde**.
- No WhatsApp, o áudio sai da conta do Twilio depois de atendido, como as fotos (decisão 0017).
- Na tela de Conversas: "Áudio · 0:42", o rótulo "Transcrição automática" e o texto. **Sem player.**
- O aviso de segurança das fotos volta a fazer sentido: "Pode escrever ou mandar um áudio".

## Consequências

- Ganha: o cliente pode falar, e o atendimento continua com as mesmas regras de privacidade do texto.
- Ganha: nada de áudio guardado, logo nada de áudio para vazar, reter ou anonimizar.
- Perde: **os áudios descartados nesta fase não poderão ser ouvidos depois**, nem quando a mídia
  guardada existir. Se a transcrição errar, a equipe só tem o texto (o rótulo "Transcrição automática"
  deixa isso claro).
- Perde: o áudio vai, inteiro, ao provedor de transcrição (fora do Brasil), antes de qualquer redação:
  não há como redigir a voz. O `llm_usage` registra provedor e região, como em qualquer chamada.
- Perde: um áudio de WhatsApp em formato sem duração legível (não Ogg) só tem o limite de tamanho antes
  de transcrever; a duração que o provedor informa é conferida depois (e acima de 3 minutos a
  transcrição é descartada).
- Custo: a etapa Áudio aparece na tela de IA com o custo por minuto e os minutos do período.

## Quando rever

Quando a mídia guardada existir (pendência no `docs/ARCHITECTURE.md`), para decidir se a equipe pode
ouvir os áudios novos. Também se o volume de áudio crescer a ponto de pedir uma fila com worker, ou se um
provedor de transcrição processar no Brasil.
