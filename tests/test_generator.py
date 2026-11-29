from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from catalog_tools.generate_gateway_config import CatalogoInvalido, compilar, main

from .conftest import CATALOG, RAIZ


@pytest.fixture
def catalogo(tmp_path: Path) -> Path:
    destino = tmp_path / "catalog"
    shutil.copytree(CATALOG, destino)
    return destino


def _editar(arquivo: Path, alterar) -> None:
    doc = yaml.safe_load(arquivo.read_text(encoding="utf-8"))
    alterar(doc)
    arquivo.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")


def test_nivel_0_usa_spec_path_e_nivel_1_repassa_header(catalogo):
    config, _, _ = compilar(catalogo)
    catalogo_srv = config["mcp_servers"]["catalogo"]
    assert catalogo_srv["spec_path"] == "/catalog/catalogo/openapi.curated.yaml"
    assert catalogo_srv["url"] == "https://petstore3.swagger.io/api/v3"
    assert "extra_headers" not in catalogo_srv  # nível 0 não recebe identidade do cliente

    loja = config["mcp_servers"]["loja"]
    assert loja["transport"] == "http"
    assert loja["extra_headers"] == ["x-customer-token"]
    assert loja["auth_type"] == "bearer_token"
    assert loja["auth_value"] == "os.environ/ADAPTERS_SERVICE_TOKEN"

    for servidor in config["mcp_servers"].values():
        assert servidor["allow_all_keys"] is False
        assert servidor["description"]
        assert len(servidor["access_groups"]) == 1


def test_escrita_vira_servidor_proprio_com_grupo_de_capacidade(catalogo):
    config, _, politica = compilar(catalogo)
    servidores = config["mcp_servers"]
    assert sorted(servidores) == ["catalogo", "loja", "loja_escrita"]
    assert servidores["loja"]["allowed_tools"] == ["meu_perfil", "resumo_da_loja"]
    assert servidores["loja"]["access_groups"] == ["leitura_loja"]
    assert servidores["loja_escrita"]["allowed_tools"] == ["criar_pedido"]
    assert servidores["loja_escrita"]["access_groups"] == ["escrita_loja"]
    assert servidores["loja_escrita"]["url"] == "http://domain-adapters:8000/loja_escrita/mcp"
    assert servidores["loja_escrita"]["url"] != servidores["loja"]["url"]
    # nenhum servidor mistura leitura e escrita
    for nome, servidor in servidores.items():
        tipos = {politica["tools"][f"{nome}-{t}"] for t in servidor["allowed_tools"]}
        assert len(tipos) == 1, f"{nome} mistura {tipos}"
    # grupos não colidem com nomes de servidor (ambos aparecem em /<nome>/mcp)
    grupos = {g for s in servidores.values() for g in s["access_groups"]}
    assert not grupos & set(servidores)


def test_consumidor_so_leitura_nao_recebe_escrita(catalogo):
    _, plano, _ = compilar(catalogo)
    permissoes = {nome: c["object_permission"] for nome, c in plano["consumidores"].items()}
    assert permissoes["lucy"]["mcp_access_groups"] == ["leitura_catalogo", "leitura_loja"]
    assert permissoes["lucy"]["mcp_tool_permissions"]["loja"] == ["meu_perfil", "resumo_da_loja"]
    for so_leitura in ("lucy", "claude-code"):
        assert "escrita_loja" not in permissoes[so_leitura]["mcp_access_groups"]
        assert "loja_escrita" not in permissoes[so_leitura]["mcp_tool_permissions"]
    assert permissoes["assistente"]["mcp_access_groups"] == ["escrita_loja", "leitura_catalogo", "leitura_loja"]
    assert permissoes["assistente"]["mcp_tool_permissions"]["loja_escrita"] == ["criar_pedido"]
    assert plano["consumidores"]["assistente"]["servidores"] == ["catalogo", "loja", "loja_escrita"]
    assert plano["consumidores"]["assistente"]["caminho_mcp"] == "/catalogo,loja,loja_escrita/mcp"
    assert plano["consumidores"]["lucy"]["caminho_mcp"] == "/catalogo,loja/mcp"
    # nomes sem prefixo: com prefixo o LiteLLM zera as tools do servidor (spike, item 3)
    for perm in permissoes.values():
        for tools in perm["mcp_tool_permissions"].values():
            assert not [t for t in tools if "-" in t]


def test_politica_classifica_todas_as_tools_pelo_nome_prefixado(catalogo):
    _, _, politica = compilar(catalogo)
    assert politica["separador"] == "-"
    assert politica["tools"] == {
        "catalogo-buscar_pet_por_id": "leitura",
        "catalogo-consultar_estoque": "leitura",
        "catalogo-listar_pets_por_status": "leitura",
        "loja-meu_perfil": "leitura",
        "loja-resumo_da_loja": "leitura",
        "loja_escrita-criar_pedido": "escrita",
    }


@pytest.mark.parametrize(
    "alterar",
    [
        lambda d: d["spec"].pop("writeEndpoint"),
        lambda d: d["spec"].update(writeEndpoint=d["spec"]["endpoint"]),
    ],
    ids=["sem-writeEndpoint", "writeEndpoint-igual"],
)
def test_recusa_escrita_sem_endpoint_proprio(catalogo, alterar):
    _editar(catalogo / "domains" / "loja.yaml", alterar)
    with pytest.raises(CatalogoInvalido, match="exigem spec.writeEndpoint próprio"):
        compilar(catalogo)


def test_recusa_dominio_que_colide_com_servidor_de_escrita(catalogo):
    _editar(catalogo / "domains" / "catalogo.yaml", lambda d: d["metadata"].update(name="loja_escrita"))
    with pytest.raises(CatalogoInvalido, match="'loja_escrita' gerado por um domínio colide"):
        compilar(catalogo)


def test_recusa_consumidor_sem_aprovacao(catalogo):
    _editar(catalogo / "consumers" / "lucy.yaml", lambda d: d["spec"]["domains"][1].pop("approvedBy"))
    with pytest.raises(CatalogoInvalido, match="acesso a 'loja' sem approvedBy"):
        compilar(catalogo)


def test_recusa_dominio_inexistente(catalogo):
    _editar(
        catalogo / "consumers" / "lucy.yaml",
        lambda d: d["spec"]["domains"].append({"name": "pagamentos", "access": "read", "approvedBy": "x"}),
    )
    with pytest.raises(CatalogoInvalido, match="domínio inexistente 'pagamentos'"):
        compilar(catalogo)


def test_recusa_spec_reprovada_no_lint(catalogo):
    spec = catalogo / "catalogo" / "openapi.curated.yaml"
    _editar(spec, lambda d: d["paths"]["/pet/{petId}"]["get"].update(operationId="getPetById"))
    with pytest.raises(CatalogoInvalido, match="reprovada no lint"):
        compilar(catalogo)


def test_recusa_nivel_0_com_identidade(catalogo):
    _editar(catalogo / "domains" / "catalogo.yaml", lambda d: d["spec"].update(identity="customer-token-required"))
    with pytest.raises(CatalogoInvalido, match="nível 0 exige identity: none"):
        compilar(catalogo)


def test_gerados_commitados_estao_em_dia(monkeypatch):
    monkeypatch.chdir(RAIZ)
    assert main(["--check"]) == 0
