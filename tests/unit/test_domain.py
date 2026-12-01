from datetime import UTC, datetime, timedelta

import pytest

from assessoria.modules.identity.domain.models import MemberStatus, Session, User
from assessoria.modules.identity.domain.password_policy import check_password
from assessoria.shared.domain.errors import InvalidInput
from assessoria.shared.domain.permissions import Permission, Role, can

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def make_user(**changes: object) -> User:
    user = User("u_1", "c_1", "Ana", "ana@x.com", Role.AGENT, "h", False, True, NOW)
    return user.with_changes(**changes)


class TestPermissions:
    def test_admin_tem_tudo(self) -> None:
        assert all(can(Role.ADMIN, p) for p in Permission)

    def test_gerente_sem_canais_ia_e_administradores(self) -> None:
        assert can(Role.MANAGER, Permission.TEAM_MANAGE)
        assert can(Role.MANAGER, Permission.AGENTS_MANAGE)
        for p in (Permission.CHANNELS_MANAGE, Permission.USAGE_VIEW, Permission.TEAM_MANAGE_ADMINS):
            assert not can(Role.MANAGER, p)

    def test_funcionario_so_consulta_conhecimento(self) -> None:
        assert can(Role.AGENT, Permission.KNOWLEDGE_VIEW)
        assert not can(Role.AGENT, Permission.KNOWLEDGE_MANAGE)
        assert not can(Role.AGENT, Permission.CONVERSATIONS_VIEW_ALL)


class TestPasswordPolicy:
    @pytest.mark.parametrize(
        ("value", "rule"),
        [("abc1", "8 caracteres"), ("12345678", "uma letra"), ("abcdefgh", "um número")],
    )
    def test_recusa_senha_fraca(self, value: str, rule: str) -> None:
        with pytest.raises(InvalidInput, match=rule) as err:
            check_password(value)
        assert err.value.code == "weak_password"

    def test_aceita_letra_acentuada(self) -> None:
        check_password("ação2026x")


class TestUserAndSession:
    def test_status(self) -> None:
        assert make_user().status is MemberStatus.ACTIVE
        assert make_user(must_change_password=True).status is MemberStatus.INVITED
        assert make_user(active=False, must_change_password=True).status is MemberStatus.DISABLED

    def test_sessao_expira_e_pode_ser_revogada(self) -> None:
        session = Session("s_1", "u_1", "h", NOW, NOW + timedelta(hours=1))
        assert session.is_valid(NOW)
        assert not session.is_valid(NOW + timedelta(hours=1))
        assert not Session("s_1", "u_1", "h", NOW, NOW + timedelta(hours=1), revoked_at=NOW).is_valid(NOW)
