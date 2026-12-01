from datetime import UTC, datetime

import pytest

from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import SystemClock
from assessoria.shared.infrastructure.db import UtcDateTime


def test_datas_gravadas_e_lidas_em_utc() -> None:
    t = UtcDateTime()
    assert t.process_bind_param(None, None) is None  # type: ignore[arg-type]
    assert t.process_result_value(None, None) is None  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="fuso"):
        t.process_bind_param(datetime(2026, 1, 1), None)  # type: ignore[arg-type]
    naive = t.process_result_value(datetime(2026, 1, 1), None)  # type: ignore[arg-type]
    assert naive is not None and naive.tzinfo is UTC


def test_relogio_e_ids() -> None:
    assert SystemClock().now().tzinfo is UTC
    assert new_id("u").startswith("u_") and new_id("u") != new_id("u")
