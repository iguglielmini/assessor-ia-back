import secrets


def new_id(prefix: str) -> str:
    """Id com prefixo legível (u_…, c_…), no mesmo estilo dos ids que o front já usa."""
    return f"{prefix}_{secrets.token_hex(8)}"
