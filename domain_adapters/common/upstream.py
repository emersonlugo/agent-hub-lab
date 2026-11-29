"""Cliente HTTP para a API de origem (Petstore), compartilhado pelos domínios."""

from __future__ import annotations

from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError


class NaoEncontrado(Exception):
    pass


class Upstream:
    """Wrapper fino sobre httpx: timeouts curtos e erros traduzidos para o agente.

    `transport` existe para os testes injetarem um Petstore falso (httpx.MockTransport).
    """

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 10.0):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            transport=transport,
            timeout=httpx.Timeout(timeout, connect=5.0),
            headers={"accept": "application/json"},
        )

    async def get(self, caminho: str, **params: Any) -> Any:
        return await self._request("GET", caminho, params=params or None)

    async def post(self, caminho: str, corpo: dict[str, Any]) -> Any:
        return await self._request("POST", caminho, json=corpo)

    async def _request(self, metodo: str, caminho: str, **kwargs: Any) -> Any:
        try:
            resposta = await self._client.request(metodo, caminho.lstrip("/"), **kwargs)
        except httpx.HTTPError:
            raise ToolError("serviço de origem indisponível; tente novamente em instantes") from None
        if resposta.status_code == 404:
            raise NaoEncontrado(caminho)
        if resposta.status_code >= 400:
            raise ToolError(f"serviço de origem respondeu {resposta.status_code}")
        try:
            return resposta.json()
        except ValueError:
            raise ToolError("serviço de origem devolveu resposta inválida") from None

    async def fechar(self) -> None:
        await self._client.aclose()
