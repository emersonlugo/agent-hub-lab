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
    config, _ = compilar(catalogo)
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
        assert "consumidor_lucy" in servidor["access_groups"]


def test_consumidor_so_leitura_nao_recebe_criar_pedido(catalogo):
    _, plano = compilar(catalogo)
    permissoes = {nome: c["object_permission"] for nome, c in plano["consumidores"].items()}
    assert permissoes["lucy"]["mcp_tool_permissions"]["loja"] == ["meu_perfil", "resumo_da_loja"]
    assert "criar_pedido" not in permissoes["claude-code"]["mcp_tool_permissions"]["loja"]
    assert "criar_pedido" in permissoes["assistente"]["mcp_tool_permissions"]["loja"]
    assert permissoes["lucy"]["mcp_access_groups"] == ["consumidor_lucy"]
    # nomes sem prefixo: com prefixo o LiteLLM zera as tools do servidor (spike, item 3)
    for perm in permissoes.values():
        for tools in perm["mcp_tool_permissions"].values():
            assert not [t for t in tools if "-" in t]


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
