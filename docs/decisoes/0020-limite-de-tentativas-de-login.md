# 0020. Limite de tentativas de login por e-mail e por IP, no Postgres

- Estado: Aceita
- Data: 2026-12-11

## Contexto

A senha é guardada com Argon2id e e-mail inexistente responde igual a senha errada, mas nada impedia
alguém de testar milhares de senhas no `/auth/login`. O widget já tinha limite de requisições, em memória
do processo, o que basta para uma réplica. Para o login, um limite em memória zera a cada reinício e
cada réplica conta separado, o que multiplica as tentativas permitidas.

## Decisão

- Duas contagens independentes de senhas erradas: **por e-mail** (5 em 15 minutos bloqueiam por 1
  minuto, dobrando até 15) e **por IP** (30 em 15 minutos bloqueiam por 15 minutos).
- A contagem fica no Postgres, tabela `login_attempts`, com a chave em HMAC (índice cego) do e-mail e do
  IP. Nenhum dos dois fica em claro (LGPD).
- O bloqueio é conferido antes da senha e responde `429 too_many_login_attempts` com `Retry-After`.
  Tentar durante o bloqueio não aumenta a espera.
- E-mail inexistente conta igual a um existente, para o 429 não revelar quais contas existem.
- Senha certa zera a contagem do e-mail; a do IP continua.
- Regra e limites no domínio (`ThrottlePolicy`), configuráveis por variável de ambiente; 0 desliga.

## Consequências

- Ganha: força bruta fica lenta demais para valer a pena, mesmo com várias réplicas e reinícios.
- Perde: quem souber o e-mail de alguém pode bloquear o login dessa pessoa por até 15 minutos errando
  a senha de propósito. O teto de 15 minutos limita o estrago.
- Uma leitura e uma escrita a mais no banco por tentativa de login errada.
- O limite por IP depende de o uvicorn receber o IP real (`FORWARDED_ALLOW_IPS` apontando para o Next).
  Configurado errado, todos dividem a mesma contagem por IP.

## Quando rever

Se o bloqueio do e-mail virar ferramenta de incômodo (trocar por CAPTCHA depois de N erros, ou aviso por
e-mail), se entrar Redis no projeto (mover a contagem para lá) ou se o login ganhar segundo fator.
