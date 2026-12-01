import pytest

from assessoria.container import Container
from assessoria.modules.identity.application.team import MemberPatch, NewMember
from assessoria.modules.identity.domain.models import Actor, MemberStatus
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.permissions import Role
from tests.fakes import MemoryStore


async def actor(container: Container, who: str) -> Actor:
    emails = {
        "admin": ("italo.guglielmini@gmail.com", "demoAdmin"),
        "marina": ("marina@auroracalcados.com.br", "demo"),
        "carlos": ("carlos@auroracalcados.com.br", "demo"),
    }
    return (await container.auth.login(*emails[who])).actor


def ana(role: Role = Role.AGENT, password: str = "abcd1234") -> NewMember:
    return NewMember("Ana Ribeiro", " Ana@Aurora.com.br ", role, password)


async def test_lista_so_para_quem_gerencia(container: Container) -> None:
    members = await container.team.list_members(await actor(container, "marina"))
    assert [m.name for m in members][:2] == ["Bianca Rocha", "Carlos Nunes"]
    with pytest.raises(Forbidden):
        await container.team.list_members(await actor(container, "carlos"))


async def test_responsaveis_sao_so_quem_tem_acesso(container: Container) -> None:
    names = [a.name for a in await container.team.list_assignees(await actor(container, "carlos"))]
    assert "Carlos Nunes" in names
    assert "Paula Teixeira" not in names


async def test_cadastra_com_senha_provisoria(container: Container) -> None:
    member = await container.team.create_member(await actor(container, "marina"), ana())
    assert member.email == "ana@aurora.com.br"
    assert member.status is MemberStatus.INVITED
    with pytest.raises(Conflict) as taken:
        await container.team.create_member(await actor(container, "marina"), ana())
    assert taken.value.code == "email_taken"


async def test_valida_nome_e_senha(container: Container) -> None:
    marina = await actor(container, "marina")
    with pytest.raises(InvalidInput):
        await container.team.create_member(marina, NewMember(" A ", "a@x.com", Role.AGENT, "abcd1234"))
    with pytest.raises(InvalidInput):
        await container.team.create_member(marina, ana(password="curta"))


async def test_gerente_nao_mexe_em_administrador(container: Container) -> None:
    marina = await actor(container, "marina")
    for call in (
        container.team.create_member(marina, ana(Role.ADMIN)),
        container.team.update_member(marina, "u_italo", MemberPatch(active=False)),
        container.team.update_member(marina, "u_carlos", MemberPatch(role=Role.ADMIN)),
        container.team.reset_password(marina, "u_italo", "abcd1234"),
    ):
        with pytest.raises(Forbidden) as err:
            await call
        assert err.value.code == "admin_only"


async def test_ninguem_muda_a_si_mesmo(container: Container) -> None:
    marina = await actor(container, "marina")
    with pytest.raises(Conflict, match="próprio"):
        await container.team.update_member(marina, "u_marina", MemberPatch(role=Role.AGENT))
    with pytest.raises(Conflict, match="sua senha"):
        await container.team.reset_password(marina, "u_marina", "abcd1234")


async def test_administrador_rebaixa_outro_mas_nao_a_si(container: Container) -> None:
    admin = await actor(container, "admin")
    await container.team.update_member(admin, "u_bianca", MemberPatch(role=Role.ADMIN))
    bianca = (await container.auth.login("bianca@auroracalcados.com.br", "demo")).actor
    assert (await container.team.update_member(bianca, "u_italo", MemberPatch(role=Role.MANAGER))).role is Role.MANAGER
    with pytest.raises(Conflict) as err:
        await container.team.update_member(bianca, "u_bianca", MemberPatch(active=False))
    assert err.value.code == "self_change"


async def test_ultimo_administrador_ativo_e_protegido(container: Container, store: MemoryStore) -> None:
    """Pela tela isso não acontece (quem age já é um administrador ativo), mas pode acontecer numa
    corrida: a Bianca foi rebaixada enquanto ainda tinha uma janela aberta como administradora."""
    company = (await actor(container, "admin")).company
    stale_bianca = Actor.of(store.users["u_bianca"].with_changes(role=Role.ADMIN), company)
    with pytest.raises(Conflict) as err:
        await container.team.update_member(stale_bianca, "u_italo", MemberPatch(role=Role.MANAGER))
    assert err.value.code == "last_admin"
    with pytest.raises(Conflict):
        await container.team.update_member(stale_bianca, "u_italo", MemberPatch(active=False))


async def test_desativar_e_redefinir_derrubam_sessoes(container: Container) -> None:
    admin = await actor(container, "admin")
    carlos_token = (await container.auth.login("carlos@auroracalcados.com.br", "demo")).token

    member = await container.team.reset_password(admin, "u_carlos", "nova1234x")
    assert member.status is MemberStatus.INVITED
    with pytest.raises(Exception, match="expirou"):
        await container.auth.authenticate(carlos_token)

    carlos_token = (await container.auth.login("carlos@auroracalcados.com.br", "nova1234x")).token
    await container.team.update_member(admin, "u_carlos", MemberPatch(active=False))
    with pytest.raises(Exception, match="expirou"):
        await container.auth.authenticate(carlos_token)
    with pytest.raises(Conflict) as disabled:
        await container.team.reset_password(admin, "u_carlos", "abcd1234")
    assert disabled.value.code == "member_disabled"

    assert (await container.team.update_member(admin, "u_carlos", MemberPatch(active=True))).active


async def test_pessoa_de_outra_empresa_nao_existe(container: Container, store: MemoryStore) -> None:
    store.users["u_x"] = store.users["u_carlos"].with_changes(id="u_x", company_id="c_outra", email="x@outra.com")
    admin = await actor(container, "admin")
    with pytest.raises(NotFound):
        await container.team.update_member(admin, "u_x", MemberPatch(active=False))
    with pytest.raises(NotFound):
        await container.team.reset_password(admin, "u_nada", "abcd1234")
