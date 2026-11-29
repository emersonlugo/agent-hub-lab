"""Teste ponta a ponta contra o gateway real (compose de pé + `make keys`).

Conecta como MCP client em /mcp/ e verifica:
- tools/list traz as tools dos dois domínios, prefixadas e com as anotações de `access`;
- o schema que o gateway devolve tem `enum` e limites (prova de que o schema raso acabou);
- um argumento inválido volta como erro legível, sem chegar à API;
- uma leitura declarativa funciona contra a Petstore pública;
- meu_perfil funciona com o JWT do Keycloak e falha com JWT forjado ou de usuário sem cadastro;
- criar_pedido repetido com a mesma idempotency_key é replay;
- a key `lucy` não enxerga nem consegue chamar criar_pedido;
- headers x-mcp-* forjados pelo cliente não chegam ao gateway (ingress);
- uma key feita à mão só com os grupos de leitura não alcança escrita;
- as keys do gateway batem com o plano (auditoria);
- o Tool Runtime não é alcançável de fora do compose.

Uso: python -m scripts.smoke_test
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import uuid

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from agent.conexao import conectar, headers_do_hub
from scripts._comum import carregar_env, exigir, gateway_url, ler_key, url_mcp
from scripts._idp import senha_de_teste, token_por_senha
from scripts.auditar_keys import auditar_gateway

# variantes que o LiteLLM aceita para sobrescrever a credencial do servidor (FINDINGS, item 8)
HEADERS_FORJADOS = {
    "x-mcp-loja-authorization": "Bearer forjado",
    "x-mcp-auth": "Bearer forjado",
    "x-mcp-leitura_loja-authorization": "Bearer forjado",
}
ALIAS_FEITA_A_MAO = "smoke-feita-a-mao"

falhas: list[str] = []


def verificar(condicao: bool, descricao: str, detalhe: str = "") -> None:
    print(f"[{'OK' if condicao else 'FALHOU'}] {descricao}" + (f" — {detalhe}" if detalhe and not condicao else ""))
    if not condicao:
        falhas.append(descricao)


def _texto(resultado) -> str:
    return resultado.content[0].text if resultado.content else ""


async def main() -> int:
    carregar_env()
    exigir("LITELLM_MASTER_KEY", "KC_AUTOMACAO_CLIENT_SECRET")
    url = f"{gateway_url()}/mcp/"
    usuario = os.environ.get("CUSTOMER_SUB", "theUser")
    token_valido = token_por_senha(usuario)["access_token"]
    claims = jwt.decode(token_valido, options={"verify_signature": False})
    sub = claims["cliente"]  # o cliente da loja vem do claim, não do usuário do IdP
    # forjado: mesmos claims e mesmo kid do token real, assinado com outra chave
    token_falso = jwt.encode(
        claims,
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        algorithm="RS256",
        headers={"kid": jwt.get_unverified_header(token_valido)["kid"]},
    )
    # usuário válido no IdP, mas sem o atributo da loja: o token não tem o claim `cliente`
    token_sem_cadastro = token_por_senha("sem-cadastro", senha_de_teste("user2"))["access_token"]

    async with conectar(url, headers_do_hub(ler_key("assistente"), token_valido)) as hub:
        tools = {t.name: t for t in (await hub.list_tools()).tools}
        nomes = set(tools)
        esperadas = {
            "catalogo-listar_pets_disponiveis", "catalogo-buscar_pet_por_id", "catalogo-consultar_estoque",
            "loja-resumo_da_loja", "loja-meu_perfil", "loja_escrita-criar_pedido",
        }
        verificar(esperadas <= nomes, "tools/list traz as tools dos dois domínios, prefixadas", f"recebido {sorted(nomes)}")
        anotacoes = {n: (t.annotations.read_only_hint if t.annotations else None) for n, t in tools.items()}
        verificar(
            all(anotacoes.get(n) is (not n.startswith("loja_escrita-")) for n in esperadas),
            "anotações vindas de access: read_only_hint em leitura, false em criar_pedido",
            str(anotacoes),
        )
        situacao = tools["catalogo-listar_pets_disponiveis"].input_schema.get("properties", {}).get("situacao", {})
        quantidade = tools["loja_escrita-criar_pedido"].input_schema.get("properties", {}).get("quantidade", {})
        verificar(
            situacao.get("enum") == ["available", "pending", "sold"]
            and (quantidade.get("minimum"), quantidade.get("maximum")) == (1, 10),
            "schema completo via gateway: enum de situacao e limites de quantidade",
            f"situacao={situacao} quantidade={quantidade}",
        )

    async with conectar(url_mcp("assistente"), headers_do_hub(ler_key("assistente"), token_valido)) as rota:
        nomes_rota = {t.name for t in (await rota.list_tools()).tools}
    verificar(
        nomes_rota == nomes,
        "rota com servidores na URL (caminho_mcp) traz as mesmas tools que /mcp/",
        f"{sorted(nomes_rota ^ nomes)}",
    )

    async with conectar(url, headers_do_hub(ler_key("assistente"), token_valido)) as hub:
        invalido = await hub.call_tool("catalogo-listar_pets_disponiveis", {"situacao": "vendido"})
        verificar(
            invalido.is_error and _texto(invalido) == "argumentos inválidos: `situacao` deve ser um de: available, pending, sold",
            "argumento fora do enum volta como erro legível",
            _texto(invalido)[:200],
        )

        pets = await hub.call_tool("catalogo-listar_pets_disponiveis", {"situacao": "sold"})
        itens = (pets.structured_content or {}).get("itens")
        verificar(
            not pets.is_error and isinstance(itens, list) and all(set(i) == {"id", "nome", "categoria"} for i in itens),
            "leitura declarativa com pick: catalogo-listar_pets_disponiveis contra a Petstore pública",
            _texto(pets)[:200],
        )

        perfil = await hub.call_tool("loja-meu_perfil", {})
        dados = perfil.structured_content or {}
        verificar(
            not perfil.is_error and dados.get("usuario") == sub and set(dados) == {"usuario", "nome", "situacao"},
            f"loja-meu_perfil com token válido devolve só usuário, nome e situação de {sub}",
            _texto(perfil)[:200],
        )

        pedido = {"pet_id": 10, "quantidade": 1, "idempotency_key": f"smoke-{uuid.uuid4().hex[:12]}"}
        primeiro = await hub.call_tool("loja_escrita-criar_pedido", pedido)
        repetido = await hub.call_tool("loja_escrita-criar_pedido", pedido)
        verificar(
            not primeiro.is_error and (primeiro.structured_content or {}).get("replay") is False
            and not repetido.is_error and (repetido.structured_content or {}).get("replay") is True,
            "criar_pedido repetido com a mesma idempotency_key é replay",
            f"{_texto(primeiro)[:120]} / {_texto(repetido)[:120]}",
        )

    for rotulo, token in (("JWT forjado", token_falso), ("usuário do IdP sem cadastro na loja", token_sem_cadastro)):
        async with conectar(url, headers_do_hub(ler_key("assistente"), token)) as hub:
            perfil = await hub.call_tool("loja-meu_perfil", {})
            verificar(
                perfil.is_error and _texto(perfil) == "cliente não autenticado",
                f"loja-meu_perfil com {rotulo} falha com erro genérico",
                _texto(perfil)[:200],
            )

    async with conectar(url, headers_do_hub(ler_key("lucy"), token_valido)) as lucy:
        nomes = {t.name for t in (await lucy.list_tools()).tools}
        verificar("loja_escrita-criar_pedido" not in nomes, "lucy (só-leitura) não enxerga loja_escrita-criar_pedido", str(sorted(nomes)))
        verificar("loja-meu_perfil" in nomes, "lucy enxerga as tools de leitura da loja", str(sorted(nomes)))
        tentativa = await lucy.call_tool(
            "loja_escrita-criar_pedido", {"pet_id": 1, "quantidade": 1, "idempotency_key": "smoke-lucy-0001"}
        )
        verificar(
            tentativa.is_error and "not allowed" in _texto(tentativa),
            "lucy não consegue chamar loja_escrita-criar_pedido (barrada no gateway)",
            _texto(tentativa)[:200],
        )

    async with conectar(url, {**headers_do_hub(ler_key("assistente"), token_valido), **HEADERS_FORJADOS}) as hub:
        perfil = await hub.call_tool("loja-meu_perfil", {})
        verificar(
            not perfil.is_error and "domain-adapters" not in _texto(perfil),
            "headers x-mcp-* forjados não sobrescrevem a credencial do gateway (removidos no ingress)",
            _texto(perfil)[:200],
        )

    admin = httpx.Client(
        base_url=gateway_url(), headers={"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}"}, timeout=30
    )
    try:
        # simula um admin que cria a key pela UI só com os grupos, sem mcp_tool_permissions
        criada = admin.post(
            "/key/generate",
            json={"key_alias": ALIAS_FEITA_A_MAO, "object_permission": {"mcp_access_groups": ["leitura_catalogo", "leitura_loja"]}},
        )
        criada.raise_for_status()
        async with conectar(url, headers_do_hub(criada.json()["key"], token_valido)) as hub:
            nomes = {t.name for t in (await hub.list_tools()).tools}
            tentativa = await hub.call_tool(
                "loja_escrita-criar_pedido", {"pet_id": 1, "quantidade": 1, "idempotency_key": "smoke-mao-0001"}
            )
        verificar(
            not [n for n in nomes if n.startswith("loja_escrita-")] and "loja-meu_perfil" in nomes and tentativa.is_error,
            "key feita à mão só com grupos de leitura não enxerga nem chama escrita",
            f"{sorted(nomes)} / {_texto(tentativa)[:120]}",
        )
        divergencias, _ = auditar_gateway()
        verificar(
            any(ALIAS_FEITA_A_MAO in d for d in divergencias),
            "auditoria aponta a key feita à mão como fora do plano",
            str(divergencias),
        )
    finally:
        admin.post("/key/delete", json={"key_aliases": [ALIAS_FEITA_A_MAO]})
        admin.close()
    divergencias, _ = auditar_gateway()
    verificar(not divergencias, "auditoria: keys do gateway iguais ao plano", "; ".join(divergencias))

    with socket.socket() as s:
        s.settimeout(1)
        alcancavel = s.connect_ex(("127.0.0.1", 8000)) == 0
    verificar(not alcancavel, "Tool Runtime (domain-adapters) não tem porta publicada no host (8000 fechada)")

    print(f"\n{'SMOKE OK' if not falhas else f'SMOKE FALHOU ({len(falhas)})'}")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
