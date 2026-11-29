"""Identidade do cliente: token HMAC-SHA256 no header x-customer-token.

Formato: base64url(json{"sub", "exp"}) + "." + hex(hmac_sha256(segredo, parte_base64)).

A identidade vem SEMPRE do token, nunca de argumento de tool: o agente não
consegue pedir dado de outro cliente trocando um parâmetro.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

HEADER = "x-customer-token"
# Mensagem única para qualquer falha: não dizemos ao chamador se o token faltou,
# se a assinatura é falsa ou se expirou.
MENSAGEM_GENERICA = "cliente não autenticado"


class IdentidadeInvalida(Exception):
    pass


def _b64(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode("ascii")


def _assinar(parte: str, segredo: str) -> str:
    return hmac.new(segredo.encode(), parte.encode("ascii"), hashlib.sha256).hexdigest()


def emitir_token(sub: str, segredo: str, ttl_segundos: int = 3600, agora: float | None = None) -> str:
    exp = int((agora if agora is not None else time.time()) + ttl_segundos)
    parte = _b64(json.dumps({"sub": sub, "exp": exp}, separators=(",", ":")).encode())
    return f"{parte}.{_assinar(parte, segredo)}"


def validar_token(token: str | None, segredo: str, agora: float | None = None) -> str:
    """Devolve o `sub` do token ou levanta IdentidadeInvalida."""
    if not token or token.count(".") != 1:
        raise IdentidadeInvalida("token ausente ou malformado")
    parte, assinatura = token.split(".")
    if not hmac.compare_digest(_assinar(parte, segredo), assinatura):
        raise IdentidadeInvalida("assinatura inválida")
    try:
        dados = json.loads(base64.urlsafe_b64decode(parte + "=" * (-len(parte) % 4)))
        sub, exp = dados["sub"], int(dados["exp"])
    except (ValueError, KeyError, TypeError) as exc:
        raise IdentidadeInvalida("payload inválido") from exc
    if not isinstance(sub, str) or not sub:
        raise IdentidadeInvalida("sub inválido")
    if exp <= (agora if agora is not None else time.time()):
        raise IdentidadeInvalida("token expirado")
    return sub


def cliente_da_requisicao(ctx: Context, segredo: str) -> str:
    """Extrai o cliente do header da requisição MCP; erro de tool genérico se falhar."""
    headers: Mapping[str, str] = ctx.headers or {}
    try:
        return validar_token(headers.get(HEADER), segredo)
    except IdentidadeInvalida:
        raise ToolError(MENSAGEM_GENERICA) from None
