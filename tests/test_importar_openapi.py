"""`hub import-openapi` offline, com a spec pública da Petstore v3 (1.0.27) salva em tests/fixtures."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from catalog_tools.hub import main
from catalog_tools.importar_openapi import ErroDeImportacao, carregar_spec, importar, rascunho, resolver
from catalog_tools.lint import carregar_e_validar

from .conftest import CATALOG, RAIZ

SPEC = RAIZ / "tests" / "fixtures" / "petstore3-openapi-1.0.27.json"


@pytest.fixture
def catalogo(tmp_path: Path) -> Path:
    destino = tmp_path / "catalog"
    shutil.copytree(CATALOG, destino, ignore=shutil.ignore_patterns("__pycache__"))
    return destino


def _importar(catalogo: Path, dominio: str, operacao: str) -> tuple[Path, dict, str]:
    arquivo = importar(catalogo, dominio, str(SPEC), operacao)
    texto = arquivo.read_text(encoding="utf-8")
    return arquivo, yaml.safe_load(texto), texto


def _regras(catalogo: Path, arquivo: Path) -> set[int]:
    _, problemas = carregar_e_validar(catalogo)
    return {p.regra for p in problemas if p.arquivo == arquivo}


def test_leitura_com_enum_default_e_descricao_do_parametro(catalogo):
    arquivo, doc, _ = _importar(catalogo, "catalogo", "findPetsByStatus")
    assert arquivo == catalogo / "domains" / "catalogo" / "tools" / "find_pets_by_status.yaml"
    assert doc["access"] == "read" and "confirmation" not in doc
    situacao = doc["input"]["properties"]["status"]
    assert situacao["enum"] == ["available", "pending", "sold"] and situacao["default"] == "available"
    assert situacao["description"].startswith("Status values")
    assert doc["input"]["required"] == ["status"]
    assert doc["request"] == {"method": "GET", "url": "{env.PETSTORE_API}/pet/findByStatus",
                              "query": {"status": "{input.status}"}}


def test_path_com_format_e_ref_de_resposta_resolvido(catalogo):
    _, doc, _ = _importar(catalogo, "catalogo", "getPetById")
    assert doc["input"]["properties"]["pet_id"]["format"] == "int64"
    assert doc["request"]["url"] == "{env.PETSTORE_API}/pet/{input.pet_id}"
    assert doc["errors"] == {"400": "Invalid ID supplied", "404": "Pet not found"}


def test_body_de_ref_com_schema_completo_e_escrita_protegida(catalogo):
    _, doc, _ = _importar(catalogo, "loja", "placeOrder")
    assert doc["access"] == "write" and doc["confirmation"] == "required"
    assert doc["idempotency"] == {"key_from": "input.idempotency_key"}
    propriedades = doc["input"]["properties"]
    assert propriedades["status"]["enum"] == ["placed", "approved", "delivered"]  # veio de #/components/schemas/Order
    assert propriedades["ship_date"]["format"] == "date-time"
    assert propriedades["idempotency_key"]["minLength"] == 8 and "idempotency_key" in doc["input"]["required"]
    assert doc["request"]["body"]["petId"] == "{input.pet_id}" and doc["request"]["body"]["shipDate"] == "{input.ship_date}"
    # OpenAPI 3.0 -> JSON Schema 2020-12: `example` vira `examples`
    assert propriedades["pet_id"]["examples"] == [198772] and "example" not in propriedades["pet_id"]


def test_identidade_vira_token_sub_com_revisar(catalogo):
    _, doc, texto = _importar(catalogo, "loja", "getUserByName")
    assert doc["input"]["properties"] == {}  # username saiu do input
    assert doc["request"]["url"] == "{env.PETSTORE_API}/user/{token.sub}"
    linha = next(linha for linha in texto.splitlines() if "{token.sub}" in linha)
    assert "# REVISAR" in linha


def test_header_da_api_vai_para_o_cofre(catalogo):
    _, doc, texto = _importar(catalogo, "catalogo", "deletePet")
    assert doc["request"]["headers"] == {"api_key": "{secret.API_KEY}"}
    assert "api_key" not in doc["input"]["properties"]
    assert "# REVISAR: segredo" in texto


def test_rascunho_nao_passa_no_lint_ate_ser_curado(catalogo):
    arquivo, doc, _ = _importar(catalogo, "catalogo", "getPetById")
    assert {9, 10} <= _regras(catalogo, arquivo)  # descrição vazia e exemplo de esqueleto
    doc |= {
        "description": "Detalhes de um pet pelo id. Use quando o cliente citar um pet; retorna nome e situação.",
        "response": {"pick": "{id: id, nome: name, situacao: status}"},
        "examples": [{"name": "pet 10", "input": {"pet_id": 10}, "expect": {"status": "ok"}}],
    }
    arquivo.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert _regras(catalogo, arquivo) == set()


def test_resolve_ref_de_parametro_e_ciclo():
    spec = {
        "paths": {},
        "components": {
            "parameters": {"Pagina": {"name": "page", "in": "query", "schema": {"$ref": "#/components/schemas/N"}}},
            "schemas": {
                "N": {"type": "integer", "minimum": 0, "nullable": True},
                "No": {"type": "object", "properties": {"filho": {"$ref": "#/components/schemas/No"}}},
            },
        },
    }
    assert resolver(spec, {"$ref": "#/components/parameters/Pagina"})["schema"] == {
        "type": "integer", "minimum": 0, "nullable": True,
    }
    ciclo = resolver(spec, {"$ref": "#/components/schemas/No"})
    assert "referência circular" in ciclo["properties"]["filho"]["description"]


def test_nullable_vira_tipo_null():
    spec = carregar_spec(str(SPEC))
    spec["components"]["schemas"]["Order"]["properties"]["quantity"]["nullable"] = True
    doc, _ = rascunho(spec, "placeOrder", yaml.safe_load((CATALOG / "domains" / "loja" / "domain.yaml").read_text()))
    assert doc["input"]["properties"]["quantity"]["type"] == ["integer", "null"]


def test_erros_claros(catalogo):
    with pytest.raises(ErroDeImportacao, match="operação 'naoExiste' não está na spec"):
        importar(catalogo, "loja", str(SPEC), "naoExiste")
    with pytest.raises(ErroDeImportacao, match="domínio 'credito' não existe"):
        importar(catalogo, "credito", str(SPEC), "getPetById")
    importar(catalogo, "catalogo", str(SPEC), "getInventory")
    with pytest.raises(ErroDeImportacao, match="já existe"):
        importar(catalogo, "catalogo", str(SPEC), "getInventory")


def test_cli(catalogo, capsys):
    assert main(["--catalog", str(catalogo), "import-openapi", "--domain", "catalogo", "--spec", str(SPEC),
                 "--operation", "findPetsByTags", "--name", "buscar_por_tags"]) == 0
    assert (catalogo / "domains" / "catalogo" / "tools" / "buscar_por_tags.yaml").is_file()
    assert "rascunho:" in capsys.readouterr().out
    assert main(["--catalog", str(catalogo), "lint"]) == 1  # o rascunho reprova, de propósito
