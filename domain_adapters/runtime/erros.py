"""Erros do runtime e o mapeamento de erros da API (seção 4.4 da especificação)."""

from __future__ import annotations

import json
import re
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

EXPOR_MENSAGEM = "expose_upstream_message"
LIMITE_DA_MENSAGEM = 300
_CONTROLE = re.compile(r"[\x00-\x1f\x7f]+")

__all__ = ["FalhaDeTool", "ToolError", "mensagem_de_erro_http", "extrair_mensagem"]


class FalhaDeTool(Exception):
    """Erro que vira resultado de tool com isError: true. `status` rotula métricas e logs."""

    def __init__(self, mensagem: str, status: str, http_status: int | None = None) -> None:
        super().__init__(mensagem)
        self.mensagem, self.status, self.http_status = mensagem, status, http_status


def extrair_mensagem(corpo: bytes, content_type: str) -> str | None:
    """Só a mensagem da API (campo message, detail ou error), nunca o corpo inteiro."""
    texto = corpo[: 64 * 1024].decode("utf-8", errors="replace")
    mensagem: Any = None
    try:
        dados = json.loads(texto)
    except ValueError:
        dados = None
    if isinstance(dados, dict):
        for campo in ("message", "detail", "error"):
            valor = dados.get(campo)
            if isinstance(valor, str) and valor.strip():
                mensagem = valor
                break
            if isinstance(valor, list):  # formato do FastAPI: [{"msg": ...}, ...]
                msgs = [i.get("msg") for i in valor if isinstance(i, dict) and isinstance(i.get("msg"), str)]
                if msgs:
                    mensagem = "; ".join(msgs)
                    break
            if isinstance(valor, dict) and isinstance(valor.get("message"), str):
                mensagem = valor["message"]
                break
    elif dados is None and content_type.startswith("text/plain") and texto.strip():
        mensagem = texto
    if not mensagem:
        return None
    limpo = " ".join(_CONTROLE.sub(" ", str(mensagem)).split())
    return limpo[:LIMITE_DA_MENSAGEM] or None


def padrao(dominio: str, status: int) -> str:
    if status == 404:
        return f"a API do domínio {dominio} não encontrou o recurso pedido (HTTP 404)"
    if status == 429:
        return f"a API do domínio {dominio} pediu para esperar (HTTP 429); tente de novo em instantes"
    if status < 500:
        return f"a API do domínio {dominio} recusou a requisição (HTTP {status})"
    return f"a API do domínio {dominio} está indisponível (HTTP {status}); tente mais tarde"


def mensagem_de_erro_http(errors: dict[str, str], dominio: str, status: int, corpo: bytes, content_type: str) -> str:
    """Código exato -> faixa (4xx/5xx) -> padrão do runtime. `expose_upstream_message` sem
    mensagem extraível segue para o próximo nível da busca."""
    for chave in (str(status), f"{status // 100}xx"):
        regra = errors.get(chave)
        if regra is None:
            continue
        if regra != EXPOR_MENSAGEM:
            return regra
        extraida = extrair_mensagem(corpo, content_type)
        if extraida:
            return extraida
    return padrao(dominio, status)
