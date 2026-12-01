# 0001. Arquitetura hexagonal por módulo, em fatias verticais

- Estado: Aceita
- Data: 2026-11-30

## Contexto

O produto depende de muita coisa de fora que vai mudar ou ter mais de uma opção: três provedores de
IA, canais (WhatsApp pelo Twilio, Telegram, chat do site), leitura de documentos, banco com vetores.
O front já estava pronto contra uma API simulada, então cada parte do backend precisava terminar
ligada a uma tela de verdade. O time é pequeno, e camadas demais viram burocracia.

## Decisão

- **Hexagonal por módulo** (`modules/<modulo>/domain`, `application`, `adapters`), não em camadas
  globais. Tudo de um assunto fica junto.
- `domain` e `application` não importam framework nem SDK. Dependências de fora entram por
  **portas** (`ports.py`), implementadas por adaptadores. `container.py` é o único lugar que liga
  as duas pontas.
- **Porta só nasce** quando existe uma segunda implementação real ou um teste que precisa dela.
- **Fatias verticais**: cada entrega vai do banco até a tela sem mock (conversas, agentes e IA,
  conhecimento e painel, canais).

## Consequências

- Ganha: as regras são testadas em memória, sem banco nem rede, e trocar um provedor ou um canal é
  um adaptador novo, sem mexer nas regras. Cada fatia termina usável.
- Perde: mais arquivos por assunto (porta, adaptador, fake de teste) e um pouco de repetição entre
  o adaptador SQL e o fake em memória.

## Quando rever

Se um módulo ficar só com CRUD sem regra, ele pode ser mais simples. Se a dupla virar um time
grande, vale avaliar separar módulos em serviços, mas só com motivo concreto (escala, deploy).
