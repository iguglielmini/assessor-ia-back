"""Regra de senha, igual à do front (`features/auth/password.ts`).

Vale para a senha provisória e para a definitiva: pelo menos 8 caracteres, com letra e número.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from assessoria.shared.domain.errors import InvalidInput

_RULES: tuple[tuple[str, Callable[[str], bool]], ...] = (
    ("pelo menos 8 caracteres", lambda v: len(v) >= 8),
    ("uma letra", lambda v: re.search(r"[^\W\d_]", v) is not None),
    ("um número", lambda v: re.search(r"\d", v) is not None),
)


def check_password(value: str) -> None:
    for label, test in _RULES:
        if not test(value):
            raise InvalidInput(
                f"A senha precisa ter {label}.",
                code="weak_password",
            )
