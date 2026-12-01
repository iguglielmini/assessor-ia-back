"""Segunda barreira para logs: todo registro passa pelo redator antes de chegar a um handler.

É só uma rede de segurança. A regra continua sendo não logar conteúdo de mensagem, telefone,
e-mail, token nem chave. O filtro é aplicado na criação do registro (`LogRecordFactory`), então
vale para qualquer logger e handler, inclusive os do uvicorn.
"""

from __future__ import annotations

import logging
import traceback
from typing import Any

from assessoria.shared.domain.privacy import PiiRedactor

_installed: list[PiiRedactor] = []


def install_log_redaction(redactor: PiiRedactor) -> None:
    """Idempotente: instalar duas vezes troca o redator, sem empilhar fábricas."""
    if _installed:
        _installed[0] = redactor
        return
    _installed.append(redactor)
    previous = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        redact_record(record, _installed[0])
        return record

    logging.setLogRecordFactory(factory)


def redact_record(record: logging.LogRecord, redactor: PiiRedactor) -> None:
    try:
        message = record.getMessage()
    except (TypeError, ValueError):  # argumentos que não batem com o formato: guarda o texto cru
        message = str(record.msg)
    record.msg = redactor.redact(message).text
    record.args = None
    if record.exc_info and record.exc_info[1] is not None:
        # Mensagens de exceção podem carregar o dado que causou o erro.
        record.exc_text = redactor.redact("".join(traceback.format_exception(*record.exc_info))).text.rstrip()
