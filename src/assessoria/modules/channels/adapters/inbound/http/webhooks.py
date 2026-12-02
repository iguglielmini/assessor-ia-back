"""Webhooks públicos do Twilio: mensagens do WhatsApp e avisos de entrega.

Sem sessão: quem prova que o pedido veio do Twilio é a assinatura `X-Twilio-Signature`, conferida
com o Auth Token da empresa sobre a URL pública (`PUBLIC_API_URL`, o túnel em desenvolvimento) e os
parâmetros do formulário. A parte final da URL é uma chave aleatória que identifica a empresa.

A mensagem é aceita e respondida na hora (o Twilio espera no máximo 15 s); o atendimento roda
depois, em segundo plano, e as respostas saem pela API do Twilio.
"""

from __future__ import annotations

from urllib.parse import parse_qsl

from fastapi import APIRouter, BackgroundTasks, Request, Response

from assessoria.modules.identity.adapters.inbound.http.dependencies import ContainerDep
from assessoria.shared.domain.errors import InvalidInput

router = APIRouter(prefix="/webhooks/twilio", tags=["webhooks"], include_in_schema=False)

#: Resposta vazia em TwiML: o Twilio não manda nada por conta própria.
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
MAX_BODY = 64 * 1024


async def _form(request: Request) -> dict[str, str]:
    body = await request.body()
    if len(body) > MAX_BODY:
        raise InvalidInput("Pedido grande demais.", code="payload_too_large")
    return dict(parse_qsl(body.decode("utf-8", errors="replace"), keep_blank_values=True))


def _public_url(container: ContainerDep, request: Request) -> str:
    # O Twilio assina a URL que ele chamou: a pública, não a que chegou aqui depois do túnel.
    return f"{container.settings.public_api_url.rstrip('/')}{request.url.path}"


@router.post("/whatsapp/{key}")
async def whatsapp_message(
    key: str, request: Request, background: BackgroundTasks, container: ContainerDep
) -> Response:
    params = await _form(request)
    signature = request.headers.get("X-Twilio-Signature", "")
    delivery = await container.whatsapp_inbound.accept(key, _public_url(container, request), params, signature)
    if delivery is not None:
        background.add_task(container.whatsapp_inbound.deliver, delivery)
    return Response(EMPTY_TWIML, media_type="text/xml")


@router.post("/status/{key}")
async def message_status(key: str, request: Request, container: ContainerDep) -> Response:
    params = await _form(request)
    signature = request.headers.get("X-Twilio-Signature", "")
    await container.whatsapp_inbound.status(key, _public_url(container, request), params, signature)
    return Response(status_code=204)
