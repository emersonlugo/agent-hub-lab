"""Teste ponta a ponta contra o gateway real (compose de pé + `make keys`).

Conecta como MCP client em /mcp/ e verifica:
- tools/list traz as tools dos dois domínios, prefixadas;
- uma tool de nível 0 funciona contra a API pública;
- meu_perfil funciona com token válido e falha com token inválido;
- a key `lucy` não enxerga nem consegue chamar criar_pedido;
- o adaptador não é alcançável de fora do compose.

Uso: python -m scripts.smoke_test
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys

from agent.conexao import conectar, headers_do_hub
from domain_adapters.common.identity import emitir_token
from scripts._comum import carregar_env, exigir, gateway_url, ler_key

falhas: list[str] = []


def verificar(condicao: bool, descricao: str, detalhe: str = "") -> None:
    print(f"[{'OK' if condicao else 'FALHOU'}] {descricao}" + (f" — {detalhe}" if detalhe and not condicao else ""))
    if not condicao:
        falhas.append(descricao)


def _texto(resultado) -> str:
    return resultado.content[0].text if resultado.content else ""


async def main() -> int:
    carregar_env()
    exigir("IDENTITY_HMAC_SECRET")
    url = f"{gateway_url()}/mcp/"
    sub = os.environ.get("CUSTOMER_SUB", "user2")
    token_valido = emitir_token(sub, os.environ["IDENTITY_HMAC_SECRET"], ttl_segundos=600)
    token_falso = emitir_token(sub, "segredo-que-o-gateway-nao-conhece", ttl_segundos=600)

    async with conectar(url, headers_do_hub(ler_key("assistente"), token_valido)) as hub:
        nomes = {t.name for t in (await hub.list_tools()).tools}
        esperadas = {
            "catalogo-listar_pets_por_status", "catalogo-buscar_pet_por_id", "catalogo-consultar_estoque",
            "loja-resumo_da_loja", "loja-meu_perfil", "loja-criar_pedido",
        }
        verificar(esperadas <= nomes, "tools/list traz as tools dos dois domínios, prefixadas", f"recebido {sorted(nomes)}")

        pets = await hub.call_tool("catalogo-listar_pets_por_status", {"status": "available"})
        try:
            lista = json.loads(_texto(pets))
        except ValueError:
            lista = None
        verificar(
            not pets.is_error and isinstance(lista, list),
            "nível 0: catalogo-listar_pets_por_status responde contra a Petstore pública",
            _texto(pets)[:200],
        )

        perfil = await hub.call_tool("loja-meu_perfil", {})
        try:
            dados = json.loads(_texto(perfil))
        except ValueError:
            dados = {}
        verificar(
            not perfil.is_error and dados.get("usuario") == sub and set(dados) == {"usuario", "nome", "situacao"},
            f"nível 1: loja-meu_perfil com token válido devolve só usuário, nome e situação de {sub}",
            _texto(perfil)[:200],
        )

    async with conectar(url, headers_do_hub(ler_key("assistente"), token_falso)) as hub:
        perfil = await hub.call_tool("loja-meu_perfil", {})
        verificar(
            perfil.is_error and "cliente não autenticado" in _texto(perfil),
            "nível 1: loja-meu_perfil com token falso falha com erro genérico",
            _texto(perfil)[:200],
        )

    async with conectar(url, headers_do_hub(ler_key("lucy"), token_valido)) as lucy:
        nomes = {t.name for t in (await lucy.list_tools()).tools}
        verificar("loja-criar_pedido" not in nomes, "lucy (só-leitura) não enxerga loja-criar_pedido", str(sorted(nomes)))
        verificar("loja-meu_perfil" in nomes, "lucy enxerga as tools de leitura da loja", str(sorted(nomes)))
        tentativa = await lucy.call_tool(
            "loja-criar_pedido", {"pet_id": 1, "quantidade": 1, "idempotency_key": "smoke-lucy-0001"}
        )
        verificar(
            tentativa.is_error and "not allowed" in _texto(tentativa),
            "lucy não consegue chamar loja-criar_pedido (barrada no gateway)",
            _texto(tentativa)[:200],
        )

    with socket.socket() as s:
        s.settimeout(1)
        alcancavel = s.connect_ex(("127.0.0.1", 8000)) == 0
    verificar(not alcancavel, "domain-adapters não tem porta publicada no host (8000 fechada)")

    print(f"\n{'SMOKE OK' if not falhas else f'SMOKE FALHOU ({len(falhas)})'}")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
