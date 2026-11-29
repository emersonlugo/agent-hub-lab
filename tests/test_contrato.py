"""O runner do teste de contrato (`make contract`), offline: os exemplos contra uma API falsa."""

from __future__ import annotations

import httpx
import pytest

from scripts.contrato import executar_contrato

from .catalogo_de_teste import AMBIENTE, ApiFalsa, dominio, escrever, tool_escrita, tool_leitura

pytestmark = pytest.mark.anyio


async def test_confere_status_e_shape_dos_exemplos(tmp_path):
    api = ApiFalsa({
        "GET /coisas": httpx.Response(200, json=[{"id": 1}]),
        "GET /clientes/ana": httpx.Response(200, json={"nome": "Ana"}),
        "GET /sumida": httpx.Response(404),
    })
    tools = [
        tool_leitura("lista_ok", examples=[{"name": "lista", "input": {}, "expect": {"status": "ok", "shape": {"type": "array"}}}]),
        tool_leitura("shape_errado", examples=[{"name": "objeto?", "input": {}, "expect": {"status": "ok", "shape": {"type": "object"}}}]),
        tool_leitura("perfil", input={"type": "object", "properties": {}},
                     request={"method": "GET", "url": "{env.API_BASE}/clientes/{token.cliente}"},
                     examples=[{"name": "ana", "customer": "ana", "input": {}, "expect": {"status": "ok", "shape": {"required": ["nome"]}}}]),
        tool_leitura("sumida", request={"method": "GET", "url": "{env.API_BASE}/sumida"},
                     examples=[{"name": "404", "input": {}, "expect": {"status": "error"}}]),
        tool_escrita(),
    ]
    pasta = escrever(tmp_path, tools, doc_dominio=dominio(identity="customer-token-required"))
    casos = {c.tool: c for c in await executar_contrato(pasta, AMBIENTE, transporte=api.transporte())}
    assert casos["lista_ok"].passou and casos["perfil"].passou and casos["sumida"].passou
    assert casos["criar_coisa"].passou  # escrita roda com idempotência em memória
    assert not casos["shape_errado"].passou and casos["shape_errado"].detalhe.startswith("shape:")
    assert any(r.url.path == "/v1/clientes/ana" for r in api.requisicoes)  # customer vira o claim do token
