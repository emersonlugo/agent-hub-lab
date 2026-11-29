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
    shutil.copytree(CATALOG, destino, ignore=shutil.ignore_patterns("__pycache__"))
    return destino


def _editar(arquivo: Path, alterar) -> None:
    doc = yaml.safe_load(arquivo.read_text(encoding="utf-8"))
    alterar(doc)
    arquivo.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")


def test_todo_dominio_vai_por_url_para_o_runtime_sem_spec_path(catalogo):
    config, _, _ = compilar(catalogo)
    servidores = config["mcp_servers"]
    assert sorted(servidores) == ["catalogo", "loja", "loja_escrita"]
    for nome, servidor in servidores.items():
        assert servidor["url"] == f"http://domain-adapters:8000/{nome}/mcp"
        assert servidor["transport"] == "http"
        assert servidor["auth_type"] == "bearer_token"
        assert servidor["auth_value"] == "os.environ/ADAPTERS_SERVICE_TOKEN"
        assert servidor["allow_all_keys"] is False and servidor["description"]
        assert "spec_path" not in servidor
        # o runtime é a fonte das tools: a config não as lista (recarga sem reiniciar o gateway)
        assert "allowed_tools" not in servidor
    # identidade só para quem exige: o catálogo (identity: none) não recebe o token do cliente
    assert "extra_headers" not in servidores["catalogo"]
    assert servidores["loja"]["extra_headers"] == ["x-customer-token"]
    assert servidores["loja_escrita"]["extra_headers"] == ["x-customer-token"]


def test_escrita_em_servidor_proprio_com_grupo_de_capacidade(catalogo):
    config, _, politica = compilar(catalogo)
    servidores = config["mcp_servers"]
    assert servidores["loja"]["access_groups"] == ["leitura_loja"]
    assert servidores["loja_escrita"]["access_groups"] == ["escrita_loja"]
    assert servidores["catalogo"]["access_groups"] == ["leitura_catalogo"]
    # nenhum servidor mistura leitura e escrita
    for nome in servidores:
        tipos = {v for k, v in politica["tools"].items() if k.split("-")[0] == nome}
        assert len(tipos) == 1, f"{nome} mistura {tipos}"
    grupos = {g for s in servidores.values() for g in s["access_groups"]}
    assert not grupos & set(servidores)  # grupos e servidores aparecem em /<nome>/mcp


def test_plano_de_keys_a_partir_de_access_e_dos_consumidores(catalogo):
    _, plano, _ = compilar(catalogo)
    permissoes = {nome: c["object_permission"] for nome, c in plano["consumidores"].items()}
    assert permissoes["lucy"]["mcp_access_groups"] == ["leitura_catalogo", "leitura_loja"]
    assert permissoes["lucy"]["mcp_tool_permissions"] == {
        "catalogo": ["buscar_pet_por_id", "consultar_estoque", "listar_pets_disponiveis"],
        "loja": ["meu_perfil", "resumo_da_loja"],
    }
    for so_leitura in ("lucy", "claude-code"):
        assert "escrita_loja" not in permissoes[so_leitura]["mcp_access_groups"]
        assert "loja_escrita" not in permissoes[so_leitura]["mcp_tool_permissions"]
    assert permissoes["assistente"]["mcp_access_groups"] == ["escrita_loja", "leitura_catalogo", "leitura_loja"]
    assert permissoes["assistente"]["mcp_tool_permissions"]["loja_escrita"] == ["criar_pedido"]
    assert plano["consumidores"]["assistente"]["caminho_mcp"] == "/catalogo,loja,loja_escrita/mcp"
    assert plano["consumidores"]["lucy"]["caminho_mcp"] == "/catalogo,loja/mcp"
    # nomes sem prefixo: com prefixo o LiteLLM zera as tools do servidor (FINDINGS, item 3)
    for perm in permissoes.values():
        for tools in perm["mcp_tool_permissions"].values():
            assert not [t for t in tools if "-" in t]


def test_politica_classifica_todas_as_tools_pelo_nome_prefixado(catalogo):
    _, _, politica = compilar(catalogo)
    assert politica["tools"] == {
        "catalogo-buscar_pet_por_id": "leitura",
        "catalogo-consultar_estoque": "leitura",
        "catalogo-listar_pets_disponiveis": "leitura",
        "loja-meu_perfil": "leitura",
        "loja-resumo_da_loja": "leitura",
        "loja_escrita-criar_pedido": "escrita",
    }


def test_tool_nova_muda_so_o_plano_de_keys(catalogo):
    config_antes, plano_antes, _ = compilar(catalogo)
    origem = catalogo / "domains" / "catalogo" / "tools" / "consultar_estoque.yaml"
    nova = yaml.safe_load(origem.read_text(encoding="utf-8")) | {"name": "consultar_estoque_v2"}
    (origem.parent / "consultar_estoque_v2.yaml").write_text(yaml.safe_dump(nova, allow_unicode=True), encoding="utf-8")
    config_depois, plano_depois, _ = compilar(catalogo)
    assert config_depois == config_antes  # o gateway não precisa reiniciar
    assert "consultar_estoque_v2" in plano_depois["consumidores"]["lucy"]["object_permission"]["mcp_tool_permissions"]["catalogo"]
    assert plano_depois != plano_antes


def test_recusa_catalogo_reprovado_no_lint(catalogo):
    _editar(catalogo / "domains" / "loja" / "tools" / "meu_perfil.yaml", lambda d: d.update(description="curta"))
    with pytest.raises(CatalogoInvalido, match=r"\[regra 9 · descricao-curta\]"):
        compilar(catalogo)


def test_recusa_consumidor_sem_aprovacao(catalogo):
    _editar(catalogo / "consumers" / "lucy.yaml", lambda d: d["spec"]["domains"][1].pop("approvedBy"))
    with pytest.raises(CatalogoInvalido, match="approvedBy"):
        compilar(catalogo)


def test_gerados_commitados_estao_em_dia(monkeypatch):
    monkeypatch.chdir(RAIZ)
    assert main(["--check"]) == 0
