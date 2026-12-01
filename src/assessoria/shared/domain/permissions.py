"""Perfis e permissões. Espelho de `src/lib/permissions.ts` no front.

O front usa a mesma matriz só para esconder o que a pessoa não pode usar. Quem garante a
regra é o backend: todo caso de uso confere a permissão do usuário da sessão.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    MANAGER = "manager"
    AGENT = "agent"


class Permission(StrEnum):
    TEAM_MANAGE = "team:manage"
    TEAM_MANAGE_ADMINS = "team:manage_admins"
    CHANNELS_MANAGE = "channels:manage"
    USAGE_VIEW = "usage:view"
    #: Nome da empresa e do assessor (o que aparece para o cliente no aviso de privacidade).
    COMPANY_MANAGE = "company:manage"
    AGENTS_MANAGE = "agents:manage"
    AGENTS_TEST = "agents:test"
    KNOWLEDGE_VIEW = "knowledge:view"
    KNOWLEDGE_MANAGE = "knowledge:manage"
    REPORTS_VIEW = "reports:view"
    CONVERSATIONS_VIEW_ALL = "conversations:view_all"
    CONVERSATIONS_ASSIGN = "conversations:assign"
    CONVERSATIONS_HANDLE = "conversations:handle"


_MATRIX: dict[Role, frozenset[Permission]] = {
    # Administrador: dono da plataforma, acesso total.
    Role.ADMIN: frozenset(Permission),
    # Gerente: Painel, Conversas, Conhecimento, Agentes e Equipe (sem administradores).
    Role.MANAGER: frozenset(
        {
            Permission.TEAM_MANAGE,
            Permission.AGENTS_MANAGE,
            Permission.AGENTS_TEST,
            Permission.KNOWLEDGE_VIEW,
            Permission.KNOWLEDGE_MANAGE,
            Permission.REPORTS_VIEW,
            Permission.CONVERSATIONS_VIEW_ALL,
            Permission.CONVERSATIONS_ASSIGN,
            Permission.CONVERSATIONS_HANDLE,
        }
    ),
    # Funcionário: Painel, fila e conversas que assumiu, Conhecimento só para consulta.
    Role.AGENT: frozenset(
        {
            Permission.AGENTS_TEST,
            Permission.KNOWLEDGE_VIEW,
            Permission.REPORTS_VIEW,
            Permission.CONVERSATIONS_HANDLE,
        }
    ),
}


def can(role: Role, permission: Permission) -> bool:
    return permission in _MATRIX[role]
