"""API para tools em código (`handler: python:<modulo>.<funcao>`), seção 7 da especificação.

A função recebe `(input, ctx)`: os argumentos já validados (com defaults) e um
`ContextoDoHandler`. Devolve um dict ou lança `ToolError`, que chega ao LLM como erro legível.

    from domain_adapters.runtime.handlers import ContextoDoHandler, ToolError

    async def minha_tool(input: dict, ctx: ContextoDoHandler) -> dict:
        dados = await ctx.http.get("/recurso", params={"q": input["q"]})
        return {"total": len(dados)}

`ctx.http` só alcança a base URL do próprio domínio, com o timeout do domínio, o
rate limit e o circuit breaker dele. O cliente verificado está em `ctx.cliente`
(None num domínio com identity: none).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from domain_adapters.runtime.erros import ToolError

__all__ = ["ClienteVerificado", "ContextoDoHandler", "HttpDoDominio", "ToolError"]


@dataclass(frozen=True)
class ClienteVerificado:
    claims: Mapping[str, Any]

    @property
    def sub(self) -> str:
        return str(self.claims.get("sub", ""))

    def claim(self, nome: str) -> Any:
        return self.claims.get(nome)


class HttpDoDominio:
    """Cliente HTTP do domínio para handlers: caminho relativo à base, nunca uma URL."""

    def __init__(self, enviar: Callable[..., Awaitable[Any]]) -> None:
        self._enviar = enviar

    async def request(
        self,
        metodo: str,
        caminho: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        if not caminho.startswith("/") or "://" in caminho or ".." in caminho.split("/"):
            raise ToolError("handler: caminho inválido (use um caminho relativo à base do domínio, como /recurso)")
        return await self._enviar(metodo.upper(), caminho, params=params, json=json, headers=headers)

    async def get(self, caminho: str, *, params: Mapping[str, Any] | None = None) -> Any:
        return await self.request("GET", caminho, params=params)

    async def post(self, caminho: str, *, json: Any = None) -> Any:
        return await self.request("POST", caminho, json=json)


@dataclass
class ContextoDoHandler:
    dominio: str
    tool: str
    cliente: ClienteVerificado | None
    http: HttpDoDominio
    log: logging.Logger | logging.LoggerAdapter
    segredos: Mapping[str, str] = field(default_factory=dict, repr=False)

    def segredo(self, nome: str) -> str:
        if nome not in self.segredos:
            raise ToolError(f"o runtime não tem o segredo {nome}; avise o time do domínio")
        return self.segredos[nome]
