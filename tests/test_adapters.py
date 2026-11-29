"""Adaptador `loja` sobre HTTP real (uvicorn numa thread) com Petstore falsa."""

from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest
import uvicorn

from agent.conexao import conectar
from catalog_tools.lint_curated_spec import _e_identidade
from domain_adapters.app import Config, criar_app
from .idp_falso import IdPFalso, nova_chave
from .petstore_falso import PetstoreFalsa

TOKEN_SERVICO = "token-de-servico-de-teste"
IDP = IdPFalso()  # no módulo: os parâmetros dos testes emitem tokens na coleta


@pytest.fixture(scope="module")
def petstore() -> PetstoreFalsa:
    return PetstoreFalsa()


@pytest.fixture(scope="module")
def idp() -> IdPFalso:
    return IDP


@pytest.fixture(scope="module")
def adaptador(petstore, idp):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    config = Config(service_token=TOKEN_SERVICO, identidade=idp.config, petstore_base_url="http://petstore/api/v3")
    app = criar_app(config, petstore_transport=petstore.transporte(), jwks_transport=idp.transporte())
    servidor = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="warning"))
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()
    for _ in range(100):
        if servidor.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{porta}"
    servidor.should_exit = True
    thread.join(timeout=5)


def _headers(token_cliente: str | None = None) -> dict[str, str]:
    headers = {"authorization": f"Bearer {TOKEN_SERVICO}"}
    if token_cliente:
        headers["x-customer-token"] = token_cliente
    return headers


def test_healthz_publico_e_401_sem_token_de_servico(adaptador):
    assert httpx.get(f"{adaptador}/healthz").status_code == 200
    corpo = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    sem_token = httpx.post(f"{adaptador}/loja/mcp", json=corpo)
    assert sem_token.status_code == 401
    token_errado = httpx.post(f"{adaptador}/loja/mcp", json=corpo, headers={"authorization": "Bearer outro"})
    assert token_errado.status_code == 401


@pytest.mark.anyio
async def test_leitura_e_escrita_em_endpoints_separados(adaptador):
    async with conectar(f"{adaptador}/loja/mcp", _headers()) as cliente:
        leitura = {t.name for t in (await cliente.list_tools()).tools}
        tentativa = await cliente.call_tool("criar_pedido", {"pet_id": 1, "quantidade": 1, "idempotency_key": "x" * 10})
    async with conectar(f"{adaptador}/loja_escrita/mcp", _headers()) as cliente:
        escrita = {t.name for t in (await cliente.list_tools()).tools}
        prompts = (await cliente.list_prompts()).prompts
    assert leitura == {"resumo_da_loja", "meu_perfil"}
    assert escrita == {"criar_pedido"} and prompts == []
    # o endpoint de leitura não conhece a escrita, nem chamando pelo nome
    assert tentativa.is_error is True and "criar_pedido" in tentativa.content[0].text


@pytest.mark.anyio
async def test_tools_nao_recebem_identidade_por_argumento(adaptador):
    tools = []
    for servidor in ("loja", "loja_escrita"):
        async with conectar(f"{adaptador}/{servidor}/mcp", _headers()) as cliente:
            tools += (await cliente.list_tools()).tools
    for tool in tools:
        argumentos = tool.input_schema.get("properties", {})
        assert not [a for a in argumentos if _e_identidade(a)], f"{tool.name} recebe identidade por argumento"
        assert tool.annotations is not None
    anotacoes = {t.name: t.annotations for t in tools}
    assert anotacoes["meu_perfil"].read_only_hint is True
    assert anotacoes["resumo_da_loja"].read_only_hint is True
    assert anotacoes["criar_pedido"].read_only_hint is False


@pytest.mark.anyio
async def test_prompt_de_atendimento(adaptador):
    async with conectar(f"{adaptador}/loja/mcp", _headers()) as cliente:
        prompts = (await cliente.list_prompts()).prompts
        resultado = await cliente.get_prompt("atendimento_loja", {"objetivo": "comprar um gato"})
    assert [p.name for p in prompts] == ["atendimento_loja"]
    assert "comprar um gato" in resultado.messages[0].content.text


@pytest.mark.anyio
async def test_meu_perfil_nao_vaza_campos(adaptador, idp):
    async with conectar(f"{adaptador}/loja/mcp", _headers(idp.emitir("user2"))) as cliente:
        resultado = await cliente.call_tool("meu_perfil", {})
    assert resultado.is_error is False
    assert resultado.structured_content == {"usuario": "user2", "nome": "Ana Souza", "situacao": 1}
    texto = str(resultado.model_dump())
    for vazamento in ("segredo123", "ana@example.com", "99999", "password", "email", "phone"):
        assert vazamento not in texto


@pytest.mark.anyio
@pytest.mark.parametrize(
    "token",
    [
        None,
        IDP.emitir("user2", chave=nova_chave()),
        IDP.emitir("user2", ttl=-120),
        IDP.emitir("user2", aud="outro-servico"),
        IDP.emitir(None),
        "lixo",
    ],
    ids=["ausente", "assinatura-falsa", "expirado", "outra-audiencia", "sem-cadastro-na-loja", "malformado"],
)
async def test_meu_perfil_recusa_token_invalido(adaptador, token):
    async with conectar(f"{adaptador}/loja/mcp", _headers(token)) as cliente:
        resultado = await cliente.call_tool("meu_perfil", {})
    assert resultado.is_error is True
    # o SDK prefixa com "Error executing tool meu_perfil: "; o motivo real nunca aparece
    assert resultado.content[0].text.endswith("cliente não autenticado")
    for detalhe in ("expirad", "Expired", "assinatura", "Signature", "malformad", "ausente", "Audience", "claim"):
        assert detalhe not in resultado.content[0].text


@pytest.mark.anyio
async def test_resumo_da_loja_compoe_chamadas(adaptador, petstore, idp):
    async with conectar(f"{adaptador}/loja/mcp", _headers(idp.emitir("user2"))) as cliente:
        resultado = await cliente.call_tool("resumo_da_loja", {"limite": 1})
    assert resultado.structured_content == {
        "estoque": {"available": 2, "sold": 1},
        "disponiveis": {"total": 2, "amostra": [{"id": 1, "nome": "Rex", "categoria": "Cães"}]},
    }


@pytest.mark.anyio
async def test_criar_pedido_idempotente(adaptador, petstore, idp):
    args = {"pet_id": 1, "quantidade": 2, "idempotency_key": "pedido-teste-0001"}
    pedidos_antes = len(petstore.pedidos)
    async with conectar(f"{adaptador}/loja_escrita/mcp", _headers(idp.emitir("user2"))) as cliente:
        primeiro = await cliente.call_tool("criar_pedido", args)
        repetido = await cliente.call_tool("criar_pedido", args)
        conflito = await cliente.call_tool("criar_pedido", {**args, "quantidade": 3})
        fora_da_faixa = await cliente.call_tool("criar_pedido", {**args, "quantidade": 11, "idempotency_key": "x" * 10})

    assert primeiro.structured_content["replay"] is False
    assert repetido.structured_content["replay"] is True
    assert repetido.structured_content["pedido_id"] == primeiro.structured_content["pedido_id"]
    assert len(petstore.pedidos) == pedidos_antes + 1  # o replay não criou outro pedido
    assert conflito.is_error is True and "idempotency_key já usada" in conflito.content[0].text
    assert fora_da_faixa.is_error is True


@pytest.mark.anyio
async def test_criar_pedido_recusa_pet_indisponivel_ou_inexistente(adaptador, petstore, idp):
    pedidos_antes = len(petstore.pedidos)
    async with conectar(f"{adaptador}/loja_escrita/mcp", _headers(idp.emitir("user2"))) as cliente:
        vendido = await cliente.call_tool("criar_pedido", {"pet_id": 3, "quantidade": 1, "idempotency_key": "pet-vendido-01"})
        inexistente = await cliente.call_tool("criar_pedido", {"pet_id": 999, "quantidade": 1, "idempotency_key": "pet-sumido-01"})
    assert vendido.is_error is True and vendido.content[0].text.endswith("pet 3 não está disponível (sold)")
    assert inexistente.is_error is True and inexistente.content[0].text.endswith("pet 999 não existe")
    assert len(petstore.pedidos) == pedidos_antes  # nada foi gravado na origem


@pytest.mark.anyio
async def test_idempotencia_escopada_por_cliente(adaptador, petstore, idp):
    args = {"pet_id": 2, "quantidade": 1, "idempotency_key": "chave-compartilhada"}
    async with conectar(f"{adaptador}/loja_escrita/mcp", _headers(idp.emitir("user2"))) as cliente:
        do_user2 = await cliente.call_tool("criar_pedido", args)
    async with conectar(f"{adaptador}/loja_escrita/mcp", _headers(idp.emitir("outro"))) as cliente:
        do_outro = await cliente.call_tool("criar_pedido", args)
    assert do_outro.structured_content["replay"] is False
    assert do_outro.structured_content["pedido_id"] != do_user2.structured_content["pedido_id"]
