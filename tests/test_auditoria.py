"""Auditoria das keys contra o plano (offline: só a comparação, sem gateway)."""

from __future__ import annotations

import copy

import pytest
import yaml

from scripts.auditar_keys import auditar

from .conftest import RAIZ

PLANO = yaml.safe_load((RAIZ / "gateway" / "keys.plan.yaml").read_text(encoding="utf-8"))["consumidores"]


def _keys_do_plano() -> list[dict]:
    # mesmo formato de /key/list?return_full_object=true (com campos extras que o LiteLLM devolve)
    return [
        {"key_alias": c["key_alias"], "object_permission": {**copy.deepcopy(c["object_permission"]), "mcp_servers": []}}
        for c in PLANO.values()
    ]


def test_keys_iguais_ao_plano_passam():
    assert auditar(_keys_do_plano(), PLANO) == ([], [])


def test_ordem_das_listas_nao_importa():
    keys = _keys_do_plano()
    for key in keys:
        key["object_permission"]["mcp_access_groups"].reverse()
    assert auditar(keys, PLANO)[0] == []


@pytest.mark.parametrize(
    ("estragar", "trecho"),
    [
        (lambda ks: ks.append({"key_alias": "feita-a-mao", "object_permission": {}}), "fora do plano"),
        (lambda ks: ks.append({"key_alias": None, "object_permission": {}}), "fora do plano"),
        (lambda ks: ks.append(copy.deepcopy(ks[0])), "alias repetido"),
        (
            lambda ks: next(k for k in ks if k["key_alias"] == "lucy")["object_permission"]["mcp_access_groups"].append(
                "escrita_loja"
            ),
            "grupos",
        ),
        (
            lambda ks: next(k for k in ks if k["key_alias"] == "lucy")["object_permission"]["mcp_tool_permissions"].update(
                loja_escrita=["criar_pedido"]
            ),
            "tools",
        ),
        (
            lambda ks: next(k for k in ks if k["key_alias"] == "lucy")["object_permission"].update(mcp_servers=["loja_escrita"]),
            "concedidos direto",
        ),
    ],
    ids=["alias-desconhecido", "sem-alias", "alias-repetido", "grupo-a-mais", "tool-a-mais", "servidor-direto"],
)
def test_divergencias_sao_apontadas(estragar, trecho):
    keys = _keys_do_plano()
    estragar(keys)
    divergencias, _ = auditar(keys, PLANO)
    assert divergencias and any(trecho in d for d in divergencias), divergencias


def test_consumidor_sem_key_e_so_aviso():
    keys = [k for k in _keys_do_plano() if k["key_alias"] != "lucy"]
    divergencias, avisos = auditar(keys, PLANO)
    assert divergencias == [] and avisos == ["consumidor lucy: sem key (rode `make keys`)"]
