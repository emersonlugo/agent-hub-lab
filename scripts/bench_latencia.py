"""Latência do hop do gateway: tools/call direto no adaptador vs via gateway.

Roda DENTRO da rede do compose (`make bench`), para não medir a rede do host.
Dois cenários:
- sem_upstream: loja-meu_perfil com token de cliente inválido. O adaptador
  responde sem chamar a Petstore, então a diferença isola o custo do gateway.
- com_upstream: loja-resumo_da_loja com token válido (2 chamadas à Petstore),
  para ter a ordem de grandeza do hop frente ao tempo real de uma tool.

Caminhos: direto no adaptador; gateway pelo agregador /mcp/; gateway pela rota com
os servidores na URL (/catalogo,loja,loja_escrita/mcp); e pelo ingress (/mcp/).
"""

from __future__ import annotations

import asyncio
import os
import statistics
import sys
import time

from agent.conexao import conectar, headers_do_hub
from scripts._idp import token_por_senha

ADAPTADOR = os.environ.get("ADAPTER_URL", "http://domain-adapters:8000/loja/mcp")
GATEWAY = os.environ.get("GATEWAY_MCP_URL", "http://mcp-gateway:4000/mcp/")  # agregador
# rota com os servidores da key (caminho_mcp do plano para o assistente)
GATEWAY_ROTA = os.environ.get("GATEWAY_ROTA_URL", "http://mcp-gateway:4000/catalogo,loja,loja_escrita/mcp")
INGRESS = os.environ.get("INGRESS_MCP_URL", "http://ingress:4000/mcp/")  # caminho real dos clientes


def _percentil(amostras: list[float], p: float) -> float:
    ordenadas = sorted(amostras)
    return ordenadas[min(len(ordenadas) - 1, round(p / 100 * (len(ordenadas) - 1)))]


async def medir(url: str, headers: dict[str, str], tool: str, args: dict, n: int, aquecimento: int = 5) -> list[float]:
    async with conectar(url, headers) as cliente:
        await cliente.list_tools()
        for _ in range(aquecimento):
            await cliente.call_tool(tool, args)
        tempos = []
        for _ in range(n):
            inicio = time.perf_counter()
            await cliente.call_tool(tool, args)
            tempos.append((time.perf_counter() - inicio) * 1000)
    return tempos


async def main() -> int:
    servico = {"authorization": f"Bearer {os.environ['ADAPTERS_SERVICE_TOKEN']}"}
    key = os.environ["GATEWAY_KEY"]
    usuario = os.environ.get("CUSTOMER_SUB", "theUser")
    # o token do cliente de automação vale 5 min: sobra para o benchmark inteiro
    invalido, valido = "token-invalido", token_por_senha(usuario)["access_token"]
    n_rapido, n_real = int(os.environ.get("BENCH_N", "200")), int(os.environ.get("BENCH_N_REAL", "30"))

    cenarios = [
        ("sem_upstream", "meu_perfil", {}, invalido, n_rapido),
        ("com_upstream", "resumo_da_loja", {"limite": 3}, valido, n_real),
    ]
    print(f"{'cenário':<14} {'caminho':<10} {'n':>4} {'p50 ms':>8} {'p95 ms':>8} {'média':>8}")
    for nome, tool, args, token, n in cenarios:
        direto = await medir(ADAPTADOR, {**servico, "x-customer-token": token}, tool, args, n)
        via_gw = await medir(GATEWAY, headers_do_hub(key, token), f"loja-{tool}", args, n)
        via_rota = await medir(GATEWAY_ROTA, headers_do_hub(key, token), f"loja-{tool}", args, n)
        via_ingress = await medir(INGRESS, headers_do_hub(key, token), f"loja-{tool}", args, n)
        for rotulo, tempos in (("direto", direto), ("gw /mcp/", via_gw), ("gw rota", via_rota), ("ingress", via_ingress)):
            print(
                f"{nome:<14} {rotulo:<10} {n:>4} {_percentil(tempos, 50):>8.1f} "
                f"{_percentil(tempos, 95):>8.1f} {statistics.fmean(tempos):>8.1f}"
            )
        for rotulo, depois, antes in (("hop /mcp/", via_gw, direto), ("hop rota", via_rota, direto), ("hop borda", via_ingress, via_gw)):
            print(
                f"{nome:<14} {rotulo:<10} {'':>4} {_percentil(depois, 50) - _percentil(antes, 50):>+8.1f} "
                f"{_percentil(depois, 95) - _percentil(antes, 95):>+8.1f}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
