"""Utilidades dos scripts: .env, caminhos e keys locais (nunca commitadas)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTA_KEYS = RAIZ / ".keys"  # no .gitignore


def carregar_env(arquivo: Path = RAIZ / ".env") -> None:
    """Lê KEY=VALOR do .env sem sobrescrever o que já está no ambiente."""
    if not arquivo.is_file():
        return
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        os.environ.setdefault(chave.strip(), valor.strip().strip('"').strip("'"))


def exigir(*variaveis: str) -> None:
    faltando = [v for v in variaveis if not os.environ.get(v)]
    if faltando:
        sys.exit(f"ERRO: defina no .env: {', '.join(faltando)} (veja .env.example)")


def gateway_url() -> str:
    return os.environ.get("GATEWAY_URL", "http://localhost:4000").rstrip("/")


def url_mcp(consumidor: str) -> str:
    """URL do hub para o consumidor: a rota com os servidores dele (caminho_mcp do plano)."""
    import yaml

    plano = yaml.safe_load((RAIZ / "gateway" / "keys.plan.yaml").read_text(encoding="utf-8"))["consumidores"]
    if consumidor not in plano:
        sys.exit(f"ERRO: consumidor {consumidor!r} fora de gateway/keys.plan.yaml")
    return gateway_url() + plano[consumidor]["caminho_mcp"]


def ler_key(consumidor: str) -> str:
    arquivo = PASTA_KEYS / f"{consumidor}.key"
    if not arquivo.is_file():
        sys.exit(f"ERRO: key de {consumidor!r} não encontrada; rode `make keys`")
    return arquivo.read_text(encoding="utf-8").strip()


def salvar_key(consumidor: str, key: str) -> Path:
    PASTA_KEYS.mkdir(mode=0o700, exist_ok=True)
    arquivo = PASTA_KEYS / f"{consumidor}.key"
    arquivo.write_text(key + "\n", encoding="utf-8")
    arquivo.chmod(0o600)
    return arquivo
