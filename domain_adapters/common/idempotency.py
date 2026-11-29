"""Idempotência de escrita escopada por cliente.

A chave do registro é (escopo, idempotency_key). O Tool Runtime usa como escopo
"<dominio>/<tool>/<sub do token>" (seção 4.5 da especificação): dois clientes podem
usar a mesma chave sem colidir, e um cliente não consegue "reprisar" o pedido de outro.

Duas implementações com a mesma interface (`executar`):
- `Idempotencia` (aqui): em memória, para testes e desenvolvimento;
- `IdempotenciaPostgres` (idempotency_pg.py): persistente e segura entre réplicas,
  usada no compose.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol


class ConflitoDeIdempotencia(Exception):
    """Mesma chave reutilizada com argumentos diferentes."""


class EmAndamento(Exception):
    """Outra chamada (talvez em outra réplica) está executando a mesma chave agora."""


class RegistroDeIdempotencia(Protocol):
    async def executar(
        self,
        cliente: str,
        chave: str,
        argumentos: dict[str, Any],
        operacao: Callable[[], Awaitable[dict[str, Any]]],
    ) -> tuple[dict[str, Any], bool]: ...


@dataclass
class _Registro:
    impressao: str
    resultado: dict[str, Any]


def impressao(argumentos: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(argumentos, sort_keys=True).encode()).hexdigest()


class Idempotencia:
    def __init__(self) -> None:
        self._registros: dict[tuple[str, str], _Registro] = {}
        self._travas: dict[tuple[str, str], asyncio.Lock] = {}

    async def executar(
        self,
        cliente: str,
        chave: str,
        argumentos: dict[str, Any],
        operacao: Callable[[], Awaitable[dict[str, Any]]],
    ) -> tuple[dict[str, Any], bool]:
        """Executa `operacao` uma única vez por (cliente, chave). Devolve (resultado, replay)."""
        escopo = (cliente, chave)
        digital = impressao(argumentos)
        # trava por escopo: duas chamadas simultâneas com a mesma chave não criam dois pedidos
        async with self._travas.setdefault(escopo, asyncio.Lock()):
            registro = self._registros.get(escopo)
            if registro is not None:
                if registro.impressao != digital:
                    raise ConflitoDeIdempotencia(chave)
                return registro.resultado, True
            resultado = await operacao()
            self._registros[escopo] = _Registro(digital, resultado)
            return resultado, False
