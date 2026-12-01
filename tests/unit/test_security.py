from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher, SecretTokenGenerator


def test_argon2_confere_e_recusa() -> None:
    hasher = Argon2PasswordHasher()
    digest = hasher.hash("minhasenha9")
    assert digest.startswith("$argon2id$")
    assert hasher.verify(digest, "minhasenha9")
    assert not hasher.verify(digest, "outra")
    assert not hasher.verify("nao-e-hash", "minhasenha9")


def test_token_de_sessao() -> None:
    tokens = SecretTokenGenerator()
    a, b = tokens.new_token(), tokens.new_token()
    assert a != b and len(a) >= 40
    assert tokens.hash(a) == tokens.hash(a) and len(tokens.hash(a)) == 64
