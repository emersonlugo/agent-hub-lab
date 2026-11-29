"""Lint do catálogo: um manifesto inválido mínimo para cada uma das 12 regras (seção 6)."""

from __future__ import annotations

import pytest

from catalog_tools.lint import carregar_e_validar, e_nome_de_identidade, main

from .catalogo_de_teste import dominio, escrever, tool_escrita, tool_leitura
from .conftest import CATALOG

HANDLER_OK = "async def resumir(input, ctx):\n    return {}\n"


def _regras(tmp_path, tools, **kwargs) -> dict[int, list[str]]:
    _, problemas = carregar_e_validar(escrever(tmp_path, tools, **kwargs))
    achadas: dict[int, list[str]] = {}
    for p in problemas:
        achadas.setdefault(p.regra, []).append(str(p))
    return achadas


def test_catalogo_do_repositorio_passa(monkeypatch):
    catalogo, problemas = carregar_e_validar(CATALOG)
    assert problemas == []
    assert sorted(catalogo.dominios) == ["catalogo", "loja"]
    monkeypatch.chdir(CATALOG.parent)
    assert main([]) == 0


def test_manifestos_minimos_validos_passam(tmp_path):
    assert _regras(tmp_path, [tool_leitura(), tool_escrita()]) == {}


INVALIDOS = {
    1: [tool_leitura(access="talvez"), tool_leitura(nome_errado=1), tool_leitura(name="Ler-Coisa"),
        tool_leitura(input={"type": "object", "additionalProperties": True})],
    2: [tool_leitura(request={"method": "POST", "url": "{env.API_BASE}/coisas"}),
        tool_leitura(confirmation="required"),
        tool_leitura(idempotency={"key_from": "input.q"})],
    3: [tool_escrita(confirmation=None), tool_escrita(idempotency=None),
        tool_escrita(idempotency={"key_from": "input.valor"})],
    4: [tool_leitura(input={"type": "object", "properties": {"CustomerId": {"type": "string"}}}),
        tool_leitura(input={"type": "object", "properties": {"filtro": {"type": "object", "properties": {"e-mail": {"type": "string"}}}}})],
    5: [tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/clientes/{token.sub}"})],
    6: [tool_leitura(request={"method": "GET", "url": "https://outra.api/coisas"}),
        tool_leitura(request={"method": "GET", "url": "{env.OUTRA_BASE}/coisas"}),
        tool_leitura(request={"method": "GET", "url": "{env.API_BASE}.evil.com/coisas"})],
    7: [tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/coisas", "query": {"k": "{secret.CHAVE}"}})],
    8: [tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/coisas/{input.id}"})],
    9: [tool_leitura(description="Lista coisas.")],
    10: [tool_leitura(examples=None), tool_leitura(examples=[])],
    11: [tool_leitura(handler="python:api.handlers.resumir"), tool_leitura(request=None)],
    12: [tool_leitura(response={"pick": "[].{id: id"})],
}


@pytest.mark.parametrize(
    ("regra", "manifesto"),
    [(regra, m) for regra, ms in INVALIDOS.items() for m in ms],
    ids=[f"regra-{regra}-{i}" for regra, ms in INVALIDOS.items() for i in range(len(ms))],
)
def test_cada_regra_reprova_o_manifesto_minimo(tmp_path, regra, manifesto):
    achadas = _regras(tmp_path, [manifesto], handlers=HANDLER_OK)
    assert regra in achadas, f"esperava a regra {regra}, veio {achadas}"
    mensagem = achadas[regra][0]
    # a mensagem diz o arquivo, a regra e como corrigir
    assert f"tools/{manifesto['name']}.yaml" in mensagem
    assert f"[regra {regra} · " in mensagem and "Como corrigir:" in mensagem


def test_regra_5_aceita_token_em_dominio_com_identidade(tmp_path):
    tool = tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/clientes/{token.sub}"})
    assert _regras(tmp_path, [tool], doc_dominio=dominio(identity="customer-token-required")) == {}


def test_regra_7_aceita_segredo_em_headers(tmp_path):
    tool = tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/coisas", "headers": {"x-api-key": "{secret.CHAVE}"}})
    assert _regras(tmp_path, [tool]) == {}


def test_regra_11_handler_existente_passa_e_inexistente_reprova(tmp_path):
    tool = tool_leitura(request=None, handler="python:api.handlers.resumir")
    assert _regras(tmp_path / "a", [tool], handlers=HANDLER_OK) == {}
    achadas = _regras(tmp_path / "b", [tool], handlers="def outra(input, ctx):\n    return {}\n")
    assert "sem `def resumir`" in achadas[11][0]


def test_exemplo_que_nao_passa_no_input_reprova(tmp_path):
    tool = tool_leitura(examples=[{"name": "errado", "input": {"q": 1}, "expect": {"status": "ok"}}])
    assert "não passa no input" in _regras(tmp_path, [tool])[10][0]


@pytest.mark.parametrize("nome", ["user", "UserId", "user-id", "USER_ID", "customerId", "Cliente", "cpf", "e-mail", "phone"])
def test_nomes_de_identidade_em_qualquer_caixa_ou_separador(nome):
    assert e_nome_de_identidade(nome)


@pytest.mark.parametrize("nome", ["pet_id", "quantidade", "situacao", "usuarios_ativos_total"])
def test_nomes_comuns_nao_sao_identidade(nome):
    assert not e_nome_de_identidade(nome)


def test_consumidor_com_dominio_inexistente_reprova(tmp_path):
    consumidor = {
        "apiVersion": "agenthub/v1", "kind": "Consumer", "metadata": {"name": "bob", "owner": "x"},
        "spec": {"domains": [{"name": "pagamentos", "access": "read", "approvedBy": "x"}]},
    }
    assert "domínio inexistente 'pagamentos'" in _regras(tmp_path, [tool_leitura()], consumidores=[consumidor])[1][0]
