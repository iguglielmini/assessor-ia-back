# 0009. Custo em reais pela PTAX de venda do dia

- Estado: Aceita
- Data: 2026-12-01

## Contexto

Os provedores cobram em dólar e a tela de IA mostra o custo em reais. A primeira versão usava uma
cotação fixa na configuração, que fica errada de um dia para o outro.

## Decisão

- Cotação **PTAX de venda** do Banco Central (API pública Olinda, sem chave), a cotação oficial usada
  para converter uma despesa em dólar.
- Uma por dia, guardada em `exchange_rates`, buscada na primeira chamada de modelo do dia, sem
  agendador. Antes de sair a do dia (por volta das 13h), em fim de semana e em feriado, vale a do
  último dia útil; a busca é repetida no máximo uma vez por hora.
- Se o Banco Central falhar ou passar de 3 segundos, vale a última guardada. `USD_BRL_RATE` só vale
  enquanto não houver nenhuma.
- Cada linha de `llm_usage` grava a cotação usada: o custo de uma chamada não muda depois.

## Consequências

- Ganha: custo fiel ao dia, sem processo agendado; a consulta ao Banco Central leva só datas, nenhum
  dado da empresa.
- Perde: uma vez por hora, até a cotação do dia sair, uma chamada de modelo pode esperar até 3
  segundos pelo Banco Central.

## Quando rever

Se a empresa precisar do custo pela cotação do cartão ou da fatura do provedor, que é diferente da
PTAX.
