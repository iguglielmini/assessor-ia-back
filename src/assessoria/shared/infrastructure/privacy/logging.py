"""Segunda barreira para logs: todo registro passa pelo redator antes de chegar a um handler.

É só uma rede de segurança. A regra continua sendo não logar conteúdo de mensagem, telefone,
e-mail, token nem chave. O filtro é aplicado na criação do registro (`LogRecordFactory`), então
vale para qualquer logger e handler, inclusive os do uvicorn.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Mapping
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


def _clean(value: object, redactor: PiiRedactor) -> object:
    """Troca o argumento pelo texto redigido só se ele tinha dado pessoal; senão, mantém o original.

    Assim números continuam números (`%d` funciona) e a estrutura dos argumentos não muda: o log de
    acesso do uvicorn, por exemplo, desempacota `record.args` em (cliente, método, caminho, versão, status).
    """
    if value is None or isinstance(value, bool | int | float):
        return value
    text = str(value)
    redacted = redactor.redact(text).text
    return value if redacted == text else redacted


def redact_record(record: logging.LogRecord, redactor: PiiRedactor) -> None:
    if isinstance(record.msg, str):
        record.msg = redactor.redact(record.msg).text
    else:
        record.msg = _clean(record.msg, redactor)
    if isinstance(record.args, tuple):
        record.args = tuple(_clean(a, redactor) for a in record.args)
    elif isinstance(record.args, Mapping):
        record.args = {k: _clean(v, redactor) for k, v in record.args.items()}
    if record.exc_info and record.exc_info[1] is not None:
        # Mensagens de exceção podem carregar o dado que causou o erro.
        record.exc_text = redactor.redact("".join(traceback.format_exception(*record.exc_info))).text.rstrip()
