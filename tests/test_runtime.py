"""Tool Runtime sobre HTTP real (uvicorn numa thread), com o catálogo do repositório e a Petstore falsa."""

from __future__ import annotations

import shutil
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
import yaml

from agent.conexao import conectar
from catalog_tools.lint import e_nome_de_identidade
from domain_adapters.app import Config, criar_app

from .conftest import CATALOG
from .idp_falso import IdPFalso
from .petstore_falso import PetstoreFalsa

TOKEN_SERVICO = "token-de-servico-de-teste"
AMBIENTE = {"PETSTORE_API": "http://petstore/api/v3"}


@pytest.fixture(scope="module")
def petstore() -> PetstoreFalsa:
    return PetstoreFalsa()


@pytest.fixture(scope="module")
def idp() -> IdPFalso:
    return IdPFalso()


@pytest.fixture(scope="module")
def catalogo(tmp_path_factory) -> Path:
    """Cópia do catálogo real: o teste de recarga mexe nela sem tocar no repositório."""
    destino = tmp_path_factory.mktemp("runtime") / "catalog"
    shutil.copytree(CATALOG, destino, ignore=shutil.ignore_patterns("__pycache__"))
    return destino


@pytest.fixture(scope="module")
def runtime(petstore, idp, catalogo):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    config = Config(service_token=TOKEN_SERVICO, identidade=idp.config, catalog_dir=catalogo, ambiente=AMBIENTE)
    app = criar_app(config, api_transport=petstore.transporte(), jwks_transport=idp.transporte())
    servidor = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="warning"))
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()
    for _ in range(100):
        if servidor.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{porta}", app.runtime
    servidor.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def url(runtime) -> str:
    return runtime[0]


def _headers(token_cliente: str | None = None) -> dict[str, str]:
    headers = {"authorization": f"Bearer {TOKEN_SERVICO}"}
    if token_cliente:
        headers["x-customer-token"] = token_cliente
    return headers


async def _tools(url: str, servidor: str) -> dict:
    async with conectar(f"{url}/{servidor}/mcp", _headers()) as cliente:
        return {t.name: t for t in (await cliente.list_tools()).tools}


def test_healthz_publico_metrics_e_mcp_exigem_token_de_servico(url):
    saude = httpx.get(f"{url}/healthz").json()
    assert saude["status"] == "ok" and sorted(saude["servidores"]) == ["catalogo", "loja", "loja_escrita"]
    corpo = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert httpx.post(f"{url}/loja/mcp", json=corpo).status_code == 401
    assert httpx.post(f"{url}/catalogo/mcp", json=corpo, headers={"authorization": "Bearer outro"}).status_code == 401
    assert httpx.get(f"{url}/metrics").status_code == 401
    assert httpx.get(f"{url}/metrics", headers=_headers()).status_code == 200
    assert httpx.post(f"{url}/inexistente/mcp", json=corpo, headers=_headers()).status_code == 404


@pytest.mark.anyio
async def test_um_endpoint_por_servidor_e_escrita_separada(url):
    assert set(await _tools(url, "catalogo")) == {"listar_pets_disponiveis", "buscar_pet_por_id", "consultar_estoque"}
    assert set(await _tools(url, "loja")) == {"meu_perfil", "resumo_da_loja"}
    assert set(await _tools(url, "loja_escrita")) == {"criar_pedido"}
    async with conectar(f"{url}/loja/mcp", _headers()) as cliente:
        tentativa = await cliente.call_tool("criar_pedido", {"pet_id": 1, "quantidade": 1, "idempotency_key": "x" * 10})
    assert tentativa.is_error is True and "não existe neste servidor" in tentativa.content[0].text


@pytest.mark.anyio
async def test_schema_completo_anotacoes_e_nenhuma_identidade_por_argumento(url):
    catalogo, loja, escrita = await _tools(url, "catalogo"), await _tools(url, "loja"), await _tools(url, "loja_escrita")
    situacao = catalogo["listar_pets_disponiveis"].input_schema["properties"]["situacao"]
    assert situacao["enum"] == ["available", "pending", "sold"] and situacao["default"] == "available"
    quantidade = escrita["criar_pedido"].input_schema["properties"]["quantidade"]
    assert (quantidade["minimum"], quantidade["maximum"]) == (1, 10)
    assert escrita["criar_pedido"].input_schema["properties"]["idempotency_key"]["minLength"] == 8
    todas = {**catalogo, **loja, **escrita}
    for nome, tool in todas.items():
        assert tool.input_schema["additionalProperties"] is False
        assert not [a for a in tool.input_schema.get("properties", {}) if e_nome_de_identidade(a)], nome
        assert tool.annotations.read_only_hint is (nome != "criar_pedido")
        assert tool.annotations.idempotent_hint is True
        assert len(tool.description) >= 60


@pytest.mark.anyio
async def test_leitura_declarativa_com_projecao(url):
    async with conectar(f"{url}/catalogo/mcp", _headers()) as cliente:
        resultado = await cliente.call_tool("listar_pets_disponiveis", {})
        erro = await cliente.call_tool("listar_pets_disponiveis", {"situacao": "vendido"})
    assert resultado.structured_content == {"itens": [
        {"id": 1, "nome": "Rex", "categoria": "Cães"}, {"id": 2, "nome": "Mimi", "categoria": "Gatos"},
    ]}
    assert erro.is_error and erro.content[0].text == (
        "argumentos inválidos: `situacao` deve ser um de: available, pending, sold"
    )


@pytest.mark.anyio
async def test_meu_perfil_com_token_valido_nao_vaza_campos(url, idp):
    async with conectar(f"{url}/loja/mcp", _headers(idp.emitir("user2"))) as cliente:
        resultado = await cliente.call_tool("meu_perfil", {})
    assert resultado.is_error is False
    assert resultado.structured_content == {"usuario": "user2", "nome": "Ana Souza", "situacao": 1}
    texto = str(resultado.model_dump())
    for vazamento in ("segredo123", "ana@example.com", "99999", "password", "email", "phone"):
        assert vazamento not in texto


@pytest.mark.anyio
@pytest.mark.parametrize("caso", ["ausente", "falso", "sem-cadastro-na-loja"])
async def test_meu_perfil_recusa_token_ausente_ou_falso(url, idp, caso):
    token = {"ausente": None, "falso": "eyJ.falso.x", "sem-cadastro-na-loja": idp.emitir(None)}[caso]
    async with conectar(f"{url}/loja/mcp", _headers(token)) as cliente:
        resultado = await cliente.call_tool("meu_perfil", {})
    assert resultado.is_error is True and resultado.content[0].text == "cliente não autenticado"


@pytest.mark.anyio
async def test_resumo_da_loja_handler(url, idp):
    async with conectar(f"{url}/loja/mcp", _headers(idp.emitir("user2"))) as cliente:
        resultado = await cliente.call_tool("resumo_da_loja", {"limite": 1})
    assert resultado.structured_content == {
        "estoque_por_situacao": {"available": 2, "sold": 1},
        "disponiveis": {"total": 2, "amostra": [{"id": 1, "nome": "Rex", "categoria": "Cães"}]},
    }


@pytest.mark.anyio
async def test_criar_pedido_replay(url, petstore, idp):
    args = {"pet_id": 1, "quantidade": 2, "idempotency_key": "pedido-teste-0001"}
    antes = len(petstore.pedidos)
    async with conectar(f"{url}/loja_escrita/mcp", _headers(idp.emitir("user2", sub="sub-user2"))) as cliente:
        primeiro = await cliente.call_tool("criar_pedido", args)
        repetido = await cliente.call_tool("criar_pedido", args)
        conflito = await cliente.call_tool("criar_pedido", {**args, "quantidade": 3})
    assert primeiro.structured_content["replay"] is False and repetido.structured_content["replay"] is True
    assert repetido.structured_content["pet_id"] == 1 and repetido.structured_content["quantidade"] == 2
    assert len(petstore.pedidos) == antes + 1
    assert petstore.pedidos[-1] == {"petId": 1, "quantity": 2, "status": "placed", "complete": False}
    assert conflito.is_error and "idempotency_key já usada" in conflito.content[0].text


def _escrever_yaml(arquivo: Path, doc: dict) -> None:
    arquivo.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")


@pytest.mark.anyio
async def test_recarga_a_quente(url, runtime, catalogo):
    _, rt = runtime
    tools = catalogo / "domains" / "catalogo" / "tools"
    base = yaml.safe_load((tools / "consultar_estoque.yaml").read_text(encoding="utf-8"))

    # 1. manifesto novo aparece sem reiniciar
    _escrever_yaml(tools / "consultar_estoque_rapido.yaml", base | {"name": "consultar_estoque_rapido"})
    assert rt.recarregar() is True
    assert "consultar_estoque_rapido" in await _tools(url, "catalogo")
    async with conectar(f"{url}/catalogo/mcp", _headers()) as cliente:
        assert (await cliente.call_tool("consultar_estoque_rapido", {})).structured_content == {"available": 2, "sold": 1}
    versao_boa = rt.registro.versao

    # 2. manifesto inválido é recusado; o registro anterior continua valendo
    _escrever_yaml(tools / "quebrada.yaml", base | {"name": "quebrada", "description": "curta"})
    assert rt.recarregar() is False
    assert rt.registro.versao == versao_boa
    saude = httpx.get(f"{url}/healthz").json()
    assert saude["ultima_recarga"]["resultado"] == "recusada"
    assert any("[regra 9 · descricao-curta]" in p for p in saude["ultima_recarga"]["problemas"])
    assert "quebrada" not in await _tools(url, "catalogo")
    async with conectar(f"{url}/catalogo/mcp", _headers()) as cliente:  # o runtime segue atendendo
        assert (await cliente.call_tool("consultar_estoque_rapido", {})).is_error is False

    # 3. handler que não importa também é recusado
    (tools / "quebrada.yaml").unlink()
    handlers = catalogo / "domains" / "loja" / "handlers.py"
    original = handlers.read_text(encoding="utf-8")
    handlers.write_text(original + "\ndef quebrado(:\n", encoding="utf-8")
    assert rt.recarregar() is False and rt.registro.versao == versao_boa

    # 4. corrigido, volta a aplicar; e a tool removida some
    handlers.write_text(original, encoding="utf-8")
    (tools / "consultar_estoque_rapido.yaml").unlink()
    assert await rt.recarregar_em_segundo_plano() is True
    assert "consultar_estoque_rapido" not in await _tools(url, "catalogo")
    metricas = httpx.get(f"{url}/metrics", headers=_headers()).text
    assert 'agenthub_catalog_reloads_total{resultado="recusada"} 2' in metricas
