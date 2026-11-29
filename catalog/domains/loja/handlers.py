"""Tools em código do domínio loja: o que um manifesto (uma chamada HTTP) não descreve.

Cada função recebe `(input, ctx)` e devolve um dict ou lança ToolError
(docs/TOOL_MANIFEST_SPEC.md, seção 7). O runtime já validou o input, verificou o
cliente e aplica timeout, rate limit e circuit breaker do domínio em `ctx.http`.
"""

from __future__ import annotations

from domain_adapters.runtime.handlers import ContextoDoHandler, ToolError


async def resumo_da_loja(input: dict, ctx: ContextoDoHandler) -> dict:
    """Composição: estoque de pedidos + amostra dos pets disponíveis (duas chamadas)."""
    disponiveis = await ctx.http.get("/pet/findByStatus", params={"status": "available"})
    try:
        estoque = await ctx.http.get("/store/inventory")
    except ToolError as exc:  # a Petstore pública devolve 500 aqui com frequência: a amostra ainda vale
        ctx.log.warning("estoque indisponível: %s", exc)
        estoque = None
    amostra = [
        {"id": p.get("id"), "nome": p.get("name"), "categoria": (p.get("category") or {}).get("name")}
        for p in (disponiveis or [])[: input["limite"]]
    ]
    resumo = {
        "estoque_por_situacao": estoque,
        "disponiveis": {"total": len(disponiveis or []), "amostra": amostra},
    }
    if estoque is None:
        resumo["aviso"] = "estoque de pedidos indisponível agora; a contagem de pets disponíveis vale"
    return resumo
