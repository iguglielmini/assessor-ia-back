"""Grava no `prompts.lock` a versão atual de cada molde de prompt (decisão 0022).

Uso: `make prompts-lock` (ou `uv run python -m assessoria.scripts.prompts_lock`).

Rode quando mudar um molde de propósito e commite o arquivo junto: o diff do PR mostra qual molde
mudou. O teste `test_prompts_lock` falha enquanto o arquivo não bate com o código.
"""

from __future__ import annotations

from pathlib import Path

import assessoria.container  # noqa: F401 - importa todos os módulos, que registram os moldes
from assessoria.shared.domain.prompts import PROMPTS

LOCK = Path(__file__).resolve().parents[3] / "prompts.lock"
HEADER = (
    "# Versão de cada molde de prompt (texto fixo do código, igual para todas as empresas).\n"
    "# Gerado por `make prompts-lock`. Não edite à mão: mudou um molde, rode o comando e commite junto.\n"
)


def render(versions: dict[str, str]) -> str:
    width = max(len(name) for name in versions)
    return HEADER + "".join(f"{name.ljust(width)}  {version}\n" for name, version in versions.items())


def read(path: Path = LOCK) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.split() for line in path.read_text().splitlines() if line.strip() and not line.startswith("#"))
    return {name: version for name, version in pairs}


def main() -> None:
    before = read(LOCK)
    after = PROMPTS.all()
    LOCK.write_text(render(after))
    changed = [name for name in after if before.get(name) != after[name]]
    removed = [name for name in before if name not in after]
    if not changed and not removed:
        print("prompts.lock já estava atualizado.")
    for name in changed:
        print(f"{name}: {before.get(name, '(novo)')} → {after[name]}")
    for name in removed:
        print(f"{name}: removido")


if __name__ == "__main__":
    main()
