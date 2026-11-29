from __future__ import annotations

from catalog_tools.lint_curated_spec import lint_spec, main

from .conftest import SPEC_CURADA

DESCRICAO_BOA = "Use para testar o lint; retorna algo útil para o agente decidir o próximo passo."


def _operacao(op_id: str, **extra) -> dict:
    return {"operationId": op_id, "description": DESCRICAO_BOA, **extra}


def test_aprova_spec_curada(spec_curada):
    assert lint_spec(spec_curada) == []
    assert main([str(SPEC_CURADA)]) == 0


def test_recusa_parametro_de_identidade(spec_curada):
    spec_curada["paths"]["/user/{username}"] = {
        "get": _operacao("buscar_usuario", parameters=[{"name": "username", "in": "path"}])
    }
    spec_curada["paths"]["/pedidos"] = {
        "get": _operacao("listar_pedidos", parameters=[{"name": "customerId", "in": "query"}])
    }
    erros = "\n".join(lint_spec(spec_curada))
    assert "/user/{username}: caminho identifica pessoa ou conta" in erros
    assert "'username' identifica pessoa" in erros
    assert "'customerId' identifica pessoa" in erros


def test_recusa_identidade_via_ref(spec_curada):
    spec_curada.setdefault("components", {})["parameters"] = {"Doc": {"name": "cpf", "in": "query"}}
    spec_curada["paths"]["/pet/findByStatus"]["get"]["parameters"].append(
        {"$ref": "#/components/parameters/Doc"}
    )
    assert any("'cpf'" in e for e in lint_spec(spec_curada))


def test_recusa_escrita(spec_curada):
    spec_curada["paths"]["/pet"] = {
        "post": _operacao("cadastrar_pet", requestBody={"content": {}}),
    }
    erros = "\n".join(lint_spec(spec_curada))
    assert "POST /pet: só GET" in erros
    assert "POST /pet: requestBody" in erros


def test_recusa_requestbody_em_get(spec_curada):
    spec_curada["paths"]["/store/inventory"]["get"]["requestBody"] = {"content": {}}
    assert any("requestBody" in e for e in lint_spec(spec_curada))


def test_recusa_nome_ruim_e_duplicado(spec_curada):
    spec_curada["paths"]["/store/inventory"]["get"]["operationId"] = "getInventory"
    spec_curada["paths"]["/pet/{petId}"]["get"]["operationId"] = "listar_pets_por_status"
    erros = "\n".join(lint_spec(spec_curada))
    assert "operationId inválido 'getInventory'" in erros
    assert "'listar_pets_por_status' duplicado" in erros


def test_recusa_descricao_curta(spec_curada):
    spec_curada["paths"]["/store/inventory"]["get"]["description"] = "Retorna o estoque."
    assert any("description com 18 caracteres" in e for e in lint_spec(spec_curada))


def test_recusa_summary_que_esconderia_a_description(spec_curada):
    spec_curada["paths"]["/store/inventory"]["get"]["summary"] = "Estoque"
    assert any("remova `summary`" in e for e in lint_spec(spec_curada))


def test_recusa_spec_sem_origem(spec_curada):
    spec_curada["info"]["description"] = "Spec curada, mas sem dizer de onde veio."
    assert any("origem" in e for e in lint_spec(spec_curada))
