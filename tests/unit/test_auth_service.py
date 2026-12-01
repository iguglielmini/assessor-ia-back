from datetime import timedelta

import pytest

from assessoria.container import Container
from assessoria.shared.domain.errors import Forbidden, InvalidInput, NotAuthenticated
from tests.fakes import FixedClock, MemoryStore


async def test_login_cria_sessao_e_registra_ultimo_acesso(container: Container, store: MemoryStore) -> None:
    result = await container.auth.login("  MARINA@auroracalcados.com.br ", "demo")
    assert result.actor.user.name == "Marina Souza"
    assert result.actor.company.timezone == "America/Sao_Paulo"
    assert result.expires_in == timedelta(hours=12)
    # O banco guarda só o hash do token.
    assert all(s.token_hash != result.token for s in store.sessions.values())
    assert store.users["u_marina"].last_login_at is not None


@pytest.mark.parametrize(("email", "password"), [("marina@auroracalcados.com.br", "errada"), ("ninguem@x.com", "demo")])
async def test_credencial_errada_tem_a_mesma_resposta(container: Container, email: str, password: str) -> None:
    with pytest.raises(NotAuthenticated) as err:
        await container.auth.login(email, password)
    assert err.value.code == "invalid_credentials"


async def test_desativado_nao_entra(container: Container) -> None:
    with pytest.raises(Forbidden) as err:
        await container.auth.login("paula@auroracalcados.com.br", "demo")
    assert err.value.code == "account_disabled"


async def test_sessao_expira_e_logout_revoga(container: Container, clock: FixedClock) -> None:
    token = (await container.auth.login("carlos@auroracalcados.com.br", "demo")).token
    assert (await container.auth.authenticate(token)).user.id == "u_carlos"

    await container.auth.logout(token)
    await container.auth.logout(token)  # sair duas vezes não dá erro
    await container.auth.logout(None)
    with pytest.raises(NotAuthenticated):
        await container.auth.authenticate(token)

    token = (await container.auth.login("carlos@auroracalcados.com.br", "demo")).token
    clock.advance(hours=13)
    with pytest.raises(NotAuthenticated):
        await container.auth.authenticate(token)
    for missing in (None, "", "token-que-nao-existe"):
        with pytest.raises(NotAuthenticated):
            await container.auth.authenticate(missing)


async def test_desativado_perde_a_sessao_aberta(container: Container, store: MemoryStore) -> None:
    token = (await container.auth.login("carlos@auroracalcados.com.br", "demo")).token
    store.users["u_carlos"] = store.users["u_carlos"].with_changes(active=False)
    with pytest.raises(NotAuthenticated):
        await container.auth.authenticate(token)


async def test_primeiro_acesso_troca_a_senha_provisoria(container: Container) -> None:
    login = await container.auth.login("diego@auroracalcados.com.br", "vemo-4827-tasu")
    assert login.actor.user.must_change_password

    with pytest.raises(InvalidInput, match="número"):
        await container.auth.set_own_password(login.actor, "semnumero")
    with pytest.raises(InvalidInput) as same:
        await container.auth.set_own_password(login.actor, "vemo-4827-tasu")
    assert same.value.code == "same_password"

    actor = await container.auth.set_own_password(login.actor, "minhasenha9")
    assert not actor.user.must_change_password
    assert (await container.auth.login("diego@auroracalcados.com.br", "minhasenha9")).actor.user.id == "u_diego"
