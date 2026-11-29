"""Semântica de execução (seção 5) passo a passo, offline: executor + API falsa + IdP falso."""

from __future__ import annotations

import json

import httpx
import pytest

from domain_adapters.common.identity import ValidadorDeToken
from domain_adapters.runtime.executor import Executor
from domain_adapters.runtime.registro import construir_registro

from .catalogo_de_teste import AMBIENTE, ApiFalsa, dominio, escrever, tool_escrita, tool_leitura
from .idp_falso import IdPFalso, nova_chave

pytestmark = pytest.mark.anyio


@pytest.fixture
def api() -> ApiFalsa:
    return ApiFalsa()


@pytest.fixture
def idp() -> IdPFalso:
    return IdPFalso()


@pytest.fixture
async def novo_executor(tmp_path, api, idp):
    criados: list[Executor] = []

    async def fabricar(tools, *, identity="none", handlers=None, spec=None, segredos=None, **kwargs) -> Executor:
        pasta = escrever(tmp_path / f"c{len(criados)}", tools, doc_dominio=dominio(identity=identity, **(spec or {})),
                         handlers=handlers)
        validador = ValidadorDeToken(idp.config, transport=idp.transporte())
        executor = Executor(construir_registro(pasta, AMBIENTE), validador, transporte=api.transporte(),
                            segredos=segredos, espera_entre_tentativas=0, **kwargs)
        criados.append(executor)
        return executor

    yield fabricar
    for executor in criados:
        await executor.fechar()
        await executor.identidade.fechar()


async def _chamar(executor, nome, args=None, token=None, servidor=None):
    compilada = next(c for (s, n), c in executor.registro.tools.items() if n == nome)
    headers = {"x-customer-token": token} if token else {}
    return await executor.chamar(servidor or compilada.tool.servidor, nome, args or {}, headers)


def _texto(resultado) -> str:
    return resultado.content[0].text


# --- passo 2: validação ------------------------------------------------------------------

ENUM = tool_leitura(
    input={"type": "object", "required": ["n"], "properties": {
        "situacao": {"type": "string", "enum": ["available", "pending"], "default": "available"},
        "n": {"type": "integer", "minimum": 1, "maximum": 10},
    }},
    request={"method": "GET", "url": "{env.API_BASE}/coisas", "query": {"status": "{input.situacao}", "n": "{input.n}"}},
    examples=[{"name": "x", "input": {"n": 1}, "expect": {"status": "ok"}}],
)


@pytest.mark.parametrize(
    ("args", "esperado"),
    [
        ({"n": 1, "situacao": "vendido"}, "`situacao` deve ser um de: available, pending"),
        ({}, "`n` é obrigatório"),
        ({"n": 0}, "`n` deve ser maior ou igual a 1"),
        ({"n": 11}, "`n` deve ser menor ou igual a 10"),
        ({"n": "3"}, "`n` deve ser do tipo inteiro"),
        ({"n": 1, "cliente": "outro"}, "argumento desconhecido: `cliente`"),
    ],
)
async def test_validacao_devolve_erro_legivel_e_nao_chama_a_api(novo_executor, api, args, esperado):
    executor = await novo_executor([ENUM])
    resultado = await _chamar(executor, "ler_coisa", args)
    assert resultado.is_error is True
    assert _texto(resultado) == f"argumentos inválidos: {esperado}"
    assert api.requisicoes == []


async def test_default_do_schema_e_aplicado(novo_executor, api):
    executor = await novo_executor([ENUM])
    await _chamar(executor, "ler_coisa", {"n": 2})
    assert api.ultima.url.params.get("status") == "available"


async def test_tools_list_tem_schema_completo_e_anotacoes(novo_executor):
    executor = await novo_executor([ENUM, tool_escrita()])
    leitura = executor.registro.buscar("api", "ler_coisa").definicao
    escrita = executor.registro.buscar("api_escrita", "criar_coisa").definicao
    assert leitura.input_schema["properties"]["situacao"]["enum"] == ["available", "pending"]
    assert leitura.input_schema["properties"]["n"]["maximum"] == 10
    assert leitura.input_schema["additionalProperties"] is False
    assert (leitura.annotations.read_only_hint, leitura.annotations.idempotent_hint) == (True, True)
    assert (escrita.annotations.read_only_hint, escrita.annotations.idempotent_hint) == (False, True)
    assert executor.registro.buscar("api", "criar_coisa") is None  # escrita só no endpoint de escrita


# --- passo 5: montagem da requisição -----------------------------------------------------

PATH = tool_leitura(
    input={"type": "object", "properties": {"id": {"type": "string"}}},
    request={"method": "GET", "url": "{env.API_BASE}/coisas/{input.id}/detalhe"},
)


async def test_path_e_url_encoded(novo_executor, api):
    executor = await novo_executor([PATH])
    resultado = await _chamar(executor, "ler_coisa", {"id": "a b?ç#&"})
    assert resultado.is_error is False
    assert api.ultima.url.raw_path.decode() == "/v1/coisas/a%20b%3F%C3%A7%23%26/detalhe"


@pytest.mark.parametrize("valor", ["../admin", "a/b", ".", "..", "x.json", "a\\b", "", "a\nb"])
async def test_path_recusa_travessia_e_separadores(novo_executor, api, valor):
    executor = await novo_executor([PATH])
    resultado = await _chamar(executor, "ler_coisa", {"id": valor})
    assert resultado.is_error is True and _texto(resultado).startswith("argumentos inválidos:")
    assert api.requisicoes == []


async def test_path_sem_valor_e_erro_de_validacao(novo_executor, api):
    executor = await novo_executor([PATH])
    resultado = await _chamar(executor, "ler_coisa", {})
    assert _texto(resultado) == "argumentos inválidos: `id` é obrigatório"
    assert api.requisicoes == []


QUERY = tool_leitura(
    input={"type": "object", "properties": {
        "pagina": {"type": "integer"}, "ativo": {"type": "boolean"}, "filtro": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    }},
    request={"method": "GET", "url": "{env.API_BASE}/coisas", "query": {
        "page": "{input.pagina}", "active": "{input.ativo}", "q": "{input.filtro}", "tag": "{input.tags}",
        "busca": "nome:{input.filtro}", "fixo": 10,
    }},
)


async def test_query_envia_zero_e_false_e_omite_ausentes(novo_executor, api):
    executor = await novo_executor([QUERY])
    await _chamar(executor, "ler_coisa", {"pagina": 0, "ativo": False, "tags": ["a", "b"]})
    params = api.ultima.url.params
    assert params.get("page") == "0" and params.get("active") == "false"  # o LiteLLM sumia com eles
    assert params.get_list("tag") == ["a", "b"]
    assert "q" not in params and "busca" not in params  # placeholder sem valor omite o parâmetro
    assert params.get("fixo") == "10"


async def test_query_interpola_texto(novo_executor, api):
    executor = await novo_executor([QUERY])
    await _chamar(executor, "ler_coisa", {"filtro": "rex"})
    assert api.ultima.url.params.get("busca") == "nome:rex"


CORPO = tool_escrita(
    input={"type": "object", "required": ["idempotency_key"], "properties": {
        "valor": {"type": "integer"}, "ativo": {"type": "boolean"}, "nome": {"type": "string"},
        "preco": {"type": "number"}, "idempotency_key": {"type": "string", "minLength": 8},
    }},
    request={"method": "POST", "url": "{env.API_BASE}/coisas", "body": {
        "valor": "{input.valor}", "ativo": "{input.ativo}", "preco": "{input.preco}",
        "rotulo": "item-{input.valor}", "nome": "{input.nome}", "fixo": {"status": "placed", "complete": False},
    }},
    examples=[{"name": "x", "input": {"idempotency_key": "exemplo-01"}, "expect": {"status": "ok"}}],
)


async def test_body_preserva_tipo_e_interpola_texto(novo_executor, api):
    executor = await novo_executor([CORPO])
    await _chamar(executor, "criar_coisa", {"valor": 0, "ativo": False, "preco": 9.5, "idempotency_key": "chave-0001"})
    assert api.corpo() == {
        "valor": 0, "ativo": False, "preco": 9.5,  # tipo preservado: placeholder ocupa o valor inteiro
        "rotulo": "item-0",  # dentro de texto, vira string
        "fixo": {"status": "placed", "complete": False},  # "nome" não veio: campo omitido
    }
    assert api.ultima.headers["content-type"] == "application/json"


async def test_segredo_vai_so_no_header(novo_executor, api):
    tool = tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/coisas", "headers": {"x-api-key": "{secret.CHAVE}"}})
    executor = await novo_executor([tool], segredos={"CHAVE": "s3gr3d0"})
    await _chamar(executor, "ler_coisa")
    assert api.ultima.headers["x-api-key"] == "s3gr3d0"
    sem_segredo = await novo_executor([tool])
    resultado = await _chamar(sem_segredo, "ler_coisa")
    assert resultado.is_error and "não tem o segredo CHAVE" in _texto(resultado)


# --- passo 6: projeção e limites ---------------------------------------------------------

PETS = [{"id": i, "name": f"pet {i}", "category": {"name": "Cães"}, "photoUrls": ["x"] * 3} for i in range(1, 31)]


async def test_pick_e_max_items_com_aviso_de_corte(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(200, json=PETS)
    tool = tool_leitura(response={"pick": "[].{id: id, nome: name, categoria: category.name}", "max_items": 5})
    executor = await novo_executor([tool])
    resultado = await _chamar(executor, "ler_coisa")
    assert resultado.structured_content == {
        "itens": [{"id": i, "nome": f"pet {i}", "categoria": "Cães"} for i in range(1, 6)],
        "truncated": True,
        "omitidos": 25,
    }
    assert json.loads(_texto(resultado)) == resultado.structured_content  # TextContent = mesmo JSON


async def test_sem_pick_volta_inteira_e_corta_por_bytes(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(200, json=PETS)
    executor = await novo_executor([tool_leitura(response=None)], spec={"defaults": {"max_response_bytes": 1024}})
    resultado = await _chamar(executor, "ler_coisa")
    corpo = resultado.structured_content
    assert corpo["truncated"] is True and corpo["omitidos"] == 30 - len(corpo["itens"])
    assert corpo["itens"] == PETS[: len(corpo["itens"])] and len(corpo["itens"]) > 0
    assert len(_texto(resultado).encode()) <= 1024


async def test_objeto_acima_do_limite_vira_erro(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(200, json={"texto": "x" * 5000})
    executor = await novo_executor([tool_leitura(response=None)], spec={"defaults": {"max_response_bytes": 1024}})
    resultado = await _chamar(executor, "ler_coisa")
    assert resultado.is_error and "limite de 1024 bytes" in _texto(resultado)


async def test_mensagem_de_vazio(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(200, json=[])
    executor = await novo_executor([tool_leitura(response={"empty_message": "Nada por aqui."})])
    resultado = await _chamar(executor, "ler_coisa")
    assert resultado.structured_content == {"itens": [], "mensagem": "Nada por aqui."}


# --- passo 6: mapeamento de erros --------------------------------------------------------

ERROS = {"404": "Coisa não encontrada.", "422": "expose_upstream_message", "4xx": "Pedido recusado.", "5xx": "Fora do ar."}


@pytest.mark.parametrize(
    ("resposta", "esperado"),
    [
        (httpx.Response(404, json={"message": "nope"}), "Coisa não encontrada."),
        (httpx.Response(409, text="conflito interno"), "Pedido recusado."),
        (httpx.Response(503, text="down"), "Fora do ar."),
        (httpx.Response(422, json={"message": "valor acima do limite", "stack": "SEGREDO"}), "valor acima do limite"),
        (httpx.Response(422, json={"detail": [{"msg": "campo x"}, {"msg": "campo y"}]}), "campo x; campo y"),
        (httpx.Response(422, json={"outro": 1}), "Pedido recusado."),  # sem mensagem: segue a busca
    ],
    ids=["exato", "faixa-4xx", "faixa-5xx", "expose", "expose-fastapi", "expose-sem-mensagem"],
)
async def test_mapeamento_de_erros(novo_executor, api, resposta, esperado):
    api.rotas["GET /coisas"] = resposta
    executor = await novo_executor([tool_leitura(errors=ERROS)])
    resultado = await _chamar(executor, "ler_coisa")
    assert resultado.is_error is True and _texto(resultado) == esperado
    assert "SEGREDO" not in _texto(resultado)


async def test_expose_corta_em_300_caracteres(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(422, json={"message": "m" * 1000, "corpo": "nunca"})
    executor = await novo_executor([tool_leitura(errors=ERROS)])
    assert _texto(await _chamar(executor, "ler_coisa")) == "m" * 300


async def test_erro_sem_mapeamento_usa_padrao_do_runtime(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(400, json={"message": "detalhe interno"})
    executor = await novo_executor([tool_leitura()])
    texto = _texto(await _chamar(executor, "ler_coisa"))
    assert texto == "a API do domínio api recusou a requisição (HTTP 400)"


# --- passo 5: timeout, retries e circuit breaker ----------------------------------------

def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("lento", request=request)


async def test_retry_em_leitura_para_5xx_e_timeout(novo_executor, api):
    tool = tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/coisas", "retries": 2})
    api.rotas["GET /coisas"] = [httpx.Response(503), _timeout, httpx.Response(200, json={"ok": 1})]
    executor = await novo_executor([tool])
    resultado = await _chamar(executor, "ler_coisa")
    assert resultado.is_error is False and len(api.requisicoes) == 3


async def test_sem_retry_para_4xx(novo_executor, api):
    tool = tool_leitura(request={"method": "GET", "url": "{env.API_BASE}/coisas", "retries": 2})
    api.rotas["GET /coisas"] = httpx.Response(400)
    executor = await novo_executor([tool])
    await _chamar(executor, "ler_coisa")
    assert len(api.requisicoes) == 1


async def test_escrita_nunca_repete(novo_executor, api):
    api.rotas["POST /coisas"] = httpx.Response(503)
    executor = await novo_executor([tool_escrita()])
    resultado = await _chamar(executor, "criar_coisa", {"valor": 1, "idempotency_key": "chave-0001"})
    assert resultado.is_error and len(api.requisicoes) == 1


async def test_timeout_vira_erro_legivel(novo_executor, api):
    api.rotas["GET /coisas"] = _timeout
    executor = await novo_executor([tool_leitura()], spec={"defaults": {"timeout_ms": 250}})
    assert _texto(await _chamar(executor, "ler_coisa")) == "a API do domínio api não respondeu em 250 ms; tente de novo"


async def test_circuit_breaker_abre_e_para_de_chamar_a_api(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(500)
    executor = await novo_executor([tool_leitura()], falhas_para_abrir=2, aberto_por_segundos=60)
    await _chamar(executor, "ler_coisa")
    await _chamar(executor, "ler_coisa")
    aberto = await _chamar(executor, "ler_coisa")
    assert "circuito aberto" in _texto(aberto) and len(api.requisicoes) == 2


async def test_rate_limit_por_dominio(novo_executor, api):
    executor = await novo_executor([tool_leitura()], spec={"rateLimit": {"rps": 1}})
    primeira, segunda = await _chamar(executor, "ler_coisa"), await _chamar(executor, "ler_coisa")
    assert primeira.is_error is False
    assert segunda.is_error and "limite de requisições do domínio api" in _texto(segunda)
    assert len(api.requisicoes) == 1


# --- passo 4: idempotência ---------------------------------------------------------------

async def test_replay_e_conflito(novo_executor, api, idp):
    api.rotas["POST /coisas"] = lambda r: httpx.Response(200, json={"id": len(api.requisicoes), **json.loads(r.content)})
    tool = tool_escrita(idempotency={"key_from": "input.idempotency_key", "forward_header": "Idempotency-Key"})
    executor = await novo_executor([tool], identity="customer-token-required")
    token = idp.emitir("ana", sub="sub-ana")
    args = {"valor": 7, "idempotency_key": "chave-0001"}
    primeiro = await _chamar(executor, "criar_coisa", args, token)
    repetido = await _chamar(executor, "criar_coisa", args, idp.emitir("ana", sub="sub-ana"))
    conflito = await _chamar(executor, "criar_coisa", {**args, "valor": 8}, token)
    assert primeiro.structured_content == {"id": 1, "valor": 7, "replay": False}
    assert repetido.structured_content == {"id": 1, "valor": 7, "replay": True}
    assert conflito.is_error and "idempotency_key já usada com outros argumentos" in _texto(conflito)
    assert len(api.requisicoes) == 1 and api.ultima.headers["idempotency-key"] == "chave-0001"


async def test_idempotencia_escopada_pelo_sub(novo_executor, api, idp):
    executor = await novo_executor([tool_escrita()], identity="customer-token-required")
    args = {"valor": 7, "idempotency_key": "chave-0001"}
    await _chamar(executor, "criar_coisa", args, idp.emitir("ana", sub="sub-ana"))
    do_outro = await _chamar(executor, "criar_coisa", args, idp.emitir("bia", sub="sub-bia"))
    assert do_outro.structured_content["replay"] is False and len(api.requisicoes) == 2


async def test_falha_da_api_nao_e_memorizada(novo_executor, api):
    api.rotas["POST /coisas"] = [httpx.Response(503), httpx.Response(200, json={"id": 9})]
    executor = await novo_executor([tool_escrita()])
    args = {"valor": 1, "idempotency_key": "chave-0001"}
    assert (await _chamar(executor, "criar_coisa", args)).is_error is True
    assert (await _chamar(executor, "criar_coisa", args)).structured_content == {"id": 9, "replay": False}


# --- passo 3: identidade -----------------------------------------------------------------

PERFIL = tool_leitura(input={"type": "object", "properties": {}},
                      request={"method": "GET", "url": "{env.API_BASE}/clientes/{token.cliente}"})


@pytest.mark.parametrize("caso", ["ausente", "assinatura-falsa", "expirado", "outra-audiencia", "malformado", "sem-claim"])
async def test_identidade_invalida_tem_erro_generico(novo_executor, api, idp, caso):
    token = {
        "ausente": None,
        "assinatura-falsa": idp.emitir("ana", chave=nova_chave()),
        "expirado": idp.emitir("ana", ttl=-120),
        "outra-audiencia": idp.emitir("ana", aud="outro"),
        "malformado": "lixo",
        "sem-claim": idp.emitir(None),
    }[caso]
    executor = await novo_executor([PERFIL], identity="customer-token-required")
    resultado = await _chamar(executor, "ler_coisa", {}, token)
    assert resultado.is_error and _texto(resultado) == "cliente não autenticado"
    assert api.requisicoes == []


async def test_identidade_valida_vai_no_path(novo_executor, api, idp):
    executor = await novo_executor([PERFIL], identity="customer-token-required")
    resultado = await _chamar(executor, "ler_coisa", {}, idp.emitir("ana"))
    assert resultado.is_error is False and api.ultima.url.path == "/v1/clientes/ana"


async def test_dominio_com_identidade_exige_token_mesmo_sem_placeholder(novo_executor, api):
    executor = await novo_executor([tool_leitura()], identity="customer-token-required")
    resultado = await _chamar(executor, "ler_coisa", {})
    assert _texto(resultado) == "cliente não autenticado" and api.requisicoes == []


# --- handler ----------------------------------------------------------------------------

HANDLERS = '''
from domain_adapters.runtime.handlers import ToolError

async def compor(input, ctx):
    a = await ctx.http.get("/a", params={"n": input["n"]})
    b = await ctx.http.get("/b")
    return {"soma": a["v"] + b["v"], "cliente": ctx.cliente.claim("cliente") if ctx.cliente else None}

def recusar(input, ctx):
    raise ToolError("regra de negócio: não pode")

def lista(input, ctx):
    return [1, 2]

async def fora(input, ctx):
    return await ctx.http.get("https://evil.example/x")
'''


def _tool_handler(nome: str, funcao: str) -> dict:
    return tool_leitura(nome, request=None, handler=f"python:api.handlers.{funcao}",
                        input={"type": "object", "properties": {"n": {"type": "integer", "default": 2}}})


async def test_handler_compoe_chamadas_com_o_cliente_verificado(novo_executor, api, idp):
    api.rotas["GET /a"] = httpx.Response(200, json={"v": 1})
    api.rotas["GET /b"] = httpx.Response(200, json={"v": 2})
    executor = await novo_executor([_tool_handler("compor", "compor")], identity="customer-token-required", handlers=HANDLERS)
    resultado = await _chamar(executor, "compor", {}, idp.emitir("ana"))
    assert resultado.structured_content == {"soma": 3, "cliente": "ana"}
    assert [r.url.path for r in api.requisicoes] == ["/v1/a", "/v1/b"]
    assert api.requisicoes[0].url.params.get("n") == "2"  # default aplicado antes do handler


@pytest.mark.parametrize(
    ("funcao", "esperado"),
    [
        ("recusar", "regra de negócio: não pode"),
        ("lista", "o handler de lista devolveu list, não um objeto"),
        ("fora", "handler: caminho inválido"),
    ],
)
async def test_handler_com_erro_vira_resultado_legivel(novo_executor, funcao, esperado):
    executor = await novo_executor([_tool_handler(funcao, funcao)], handlers=HANDLERS)
    resultado = await _chamar(executor, funcao)
    assert resultado.is_error is True and _texto(resultado).startswith(esperado)


async def test_handler_usa_o_mapeamento_de_erros_da_tool(novo_executor, api):
    api.rotas["GET /a"] = httpx.Response(404)
    tool = _tool_handler("compor", "compor") | {"errors": {"404": "Não achei a."}}
    executor = await novo_executor([tool], handlers=HANDLERS)
    assert _texto(await _chamar(executor, "compor")) == "Não achei a."


# --- passo 7: métricas -------------------------------------------------------------------

async def test_metricas_por_dominio_tool_e_status(novo_executor, api):
    api.rotas["GET /coisas"] = httpx.Response(200, json=PETS)
    executor = await novo_executor([tool_leitura(response={"max_items": 2})])
    await _chamar(executor, "ler_coisa")
    await _chamar(executor, "ler_coisa", {"q": 1})
    texto = executor.metricas.prometheus()
    assert 'agenthub_tool_calls_total{dominio="api",tool="ler_coisa",status="ok"} 1' in texto
    assert 'agenthub_tool_calls_total{dominio="api",tool="ler_coisa",status="entrada_invalida"} 1' in texto
    assert 'agenthub_tool_truncated_total{dominio="api",tool="ler_coisa"} 1' in texto
    assert 'agenthub_tool_latency_ms_count{dominio="api",tool="ler_coisa"} 2' in texto
