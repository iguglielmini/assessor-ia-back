"""Conversas de exemplo prontas, para testar o que só aparece em conversa longa.

Também servem de base para a conversa de exemplo do simulador (fatia 2.1, passo 4).
Tudo inventado: nenhum dado de cliente de verdade.
"""

from __future__ import annotations

ORDER_NUMBER = "784512"
PROMISE = "pedir para a equipe conferir a entrega"

#: Assuntos do meio da conversa: perguntas que o cliente faz e o que o assistente respondeu.
_SMALL_TALK = [
    ("Vocês têm a Sandália Brisa no 37?", "Temos sim, a Sandália Brisa no 37 está disponível nas cores areia e preta."),
    ("E a Bota Serra, é boa para trilha?", "A Bota Serra tem solado de borracha e cano médio, boa para trilha leve."),
    ("Qual a diferença entre o Trilha Pro e o Trilha Lite?", "O Pro tem amortecimento extra e o Lite é mais leve."),
    ("Vocês entregam no sábado?", "As entregas acontecem de segunda a sábado, em horário comercial."),
    ("Dá para parcelar no cartão?", "Dá sim, em até 6 vezes sem juros nas compras acima de R$ 300."),
    ("O tênis Corrida Leve tem na cor branca?", "Tem, o Corrida Leve sai nas cores branca, preta e azul-marinho."),
    ("Tem meia de compressão também?", "Temos meias de compressão nos tamanhos P, M e G."),
    ("Qual o prazo para devolver um produto?", "A devolução pode ser pedida em até 7 dias depois da entrega."),
    ("Como eu sei meu número no tênis de vocês?", "A tabela de numeração está no site; em geral a forma é normal."),
    ("A sandália molha?", "A Sandália Brisa é de material sintético e pode molhar sem problema."),
    ("Vocês têm loja física?", "Temos uma loja em João Pessoa, no centro, aberta de segunda a sábado."),
    ("O frete é grátis acima de quanto?", "O frete é grátis nas compras acima de R$ 399 para todo o Nordeste."),
    ("Posso trocar a cor depois de receber?", "Pode, a troca de cor segue a mesma regra da troca de tamanho."),
    ("A Bota Serra tem no 44?", "Tem sim, a Bota Serra vai do 37 ao 45."),
    ("Qual tênis vocês indicam para caminhada?", "Para caminhada, o Corrida Leve é o mais confortável."),
    ("Tem cupom para primeira compra?", "Não temos cupom no momento, mas o Pix tem 5% de desconto."),
    ("Quanto tempo demora para chegar em Campina Grande?", "Para Campina Grande o prazo é de 2 a 4 dias úteis."),
    ("O Trilha Pro serve para corrida?", "Serve para corrida em terra; no asfalto o Corrida Leve é melhor."),
    ("A palmilha é removível?", "Nos tênis da linha Trilha a palmilha é removível."),
    ("Vocês vendem cadarço avulso?", "Vendemos cadarços avulsos em 4 cores, no site e na loja."),
    ("Tem garantia contra defeito?", "Todos os calçados têm 90 dias de garantia contra defeito de fabricação."),
    ("Como lavo o tênis?", "Lave à mão com sabão neutro e deixe secar à sombra."),
    ("A loja abre no domingo?", "Aos domingos a loja fica fechada; o site funciona todos os dias."),
    ("Tem tênis infantil?", "Temos a linha Pezinho, do 20 ao 34."),
    ("A Sandália Brisa tem salto?", "Ela tem um salto anatômico de 2 cm."),
    ("Qual a cor mais vendida do Trilha Pro?", "A cor grafite é a mais vendida do Trilha Pro."),
    ("Vocês aceitam Pix parcelado?", "No momento o Pix é só à vista, com 5% de desconto."),
    ("O Corrida Leve tem no 39?", "Tem sim, o Corrida Leve vai do 34 ao 44."),
]

#: Uns 60 balões: o pedido e a promessa aparecem no começo, e o cliente volta a eles no fim.
LONG_CONVERSATION: list[tuple[str, str]] = [
    ("customer", f"Oi, comprei um tênis e queria saber da entrega. Meu pedido é o {ORDER_NUMBER}."),
    (
        "assistant",
        f"Oi! Vou {PROMISE} do pedido {ORDER_NUMBER} e te aviso por aqui até amanhã. "
        "Enquanto isso, posso te ajudar com mais alguma coisa?",
    ),
    *[line for question, answer in _SMALL_TALK for line in (("customer", question), ("assistant", answer))],
]

LONG_CONVERSATION_FINAL = "E aquela conferência da entrega do meu pedido que você ficou de fazer, deu certo?"
