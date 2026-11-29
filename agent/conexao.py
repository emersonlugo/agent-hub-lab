"""Conexão MCP (Streamable HTTP) com headers próprios, sobre o SDK oficial 2.x."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Mapping

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def headers_do_hub(api_key: str | None = None, customer_token: str | None = None) -> dict[str, str]:
    """Os dois headers do Agent Hub: quem chama (key do gateway) e de quem é o dado."""
    headers: dict[str, str] = {}
    if api_key:
        headers["x-litellm-api-key"] = f"Bearer {api_key}"
    if customer_token:
        headers["x-customer-token"] = customer_token
    return headers


@contextlib.asynccontextmanager
async def conectar(url: str, headers: Mapping[str, str] | None = None, timeout: float = 30.0) -> AsyncIterator[Client]:
    async with httpx2.AsyncClient(headers=dict(headers or {}), timeout=httpx2.Timeout(timeout, read=120)) as http:
        async with Client(streamable_http_client(url, http_client=http)) as cliente:
            yield cliente
