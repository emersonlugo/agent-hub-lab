from __future__ import annotations

import copy
import socket
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parent.parent
CATALOG = RAIZ / "catalog"
SPEC_CURADA = CATALOG / "catalogo" / "openapi.curated.yaml"


_connect_original = socket.socket.connect


def _so_loopback(self, endereco):
    host = endereco[0] if isinstance(endereco, tuple) else endereco
    if host not in ("127.0.0.1", "::1", "localhost") and not isinstance(endereco, str | bytes):
        raise RuntimeError(f"testes são offline: conexão para {endereco!r} bloqueada")
    return _connect_original(self, endereco)


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    """Garante que nenhum teste fala com a internet (Petstore é sempre a falsa)."""
    monkeypatch.setattr(socket.socket, "connect", _so_loopback)


@pytest.fixture
def spec_curada() -> dict:
    return copy.deepcopy(yaml.safe_load(SPEC_CURADA.read_text(encoding="utf-8")))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
