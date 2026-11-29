"""Latência do hop do gateway: tools/call direto no Tool Runtime vs via gateway.

Roda DENTRO da rede do compose (`make bench`), para não medir a rede do host.
Cenários:
- sem_upstream: o runtime responde sem chamar a Petstore. `loja-meu_perfil` com token de
  cliente inválido (recusa no passo 3) e `catalogo-listar_pets_disponiveis` com argumento
  fora do enum (recusa no passo 2). A diferença isola o custo do gateway.
- com_upstream: `catalogo-listar_pets_disponiveis` (1 chamada, pick e max_items) e
  `loja-resumo_da_loja` (handler, 2 chamadas), para comparar o hop com uma tool real.

Caminhos: direto no runtime (/<servidor>/mcp); gateway pela rota com os servidores na URL
(caminho_mcp do assistente); e pelo ingress, na mesma rota (caminho real dos clientes).
"""

from __future__ import annotations

import asyncio
import os
import statistics
import sys
import time

from agent.conexao import conectar, headers_do_hub
from scripts._idp import token_por_senha

RUNTIME = os.environ.get("RUNTIME_URL", "http://domain-adapters:8000")
ROTA = os.environ.get("GATEWAY_ROTA", "/catalogo,loja,loja_escrita/mcp")  # caminho_mcp do assistente
GATEWAY = os.environ.get("GATEWAY_INTERNO", "http://mcp-gateway:4000")
INGRESS = os.environ.get("INGRESS_INTERNO", "http://ingress:4000")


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
        ("sem_upstream", "loja", "meu_perfil", {}, invalido, n_rapido),
        ("sem_upstream", "catalogo", "listar_pets_disponiveis", {"situacao": "vendido"}, None, n_rapido),
        ("com_upstream", "catalogo", "listar_pets_disponiveis", {"situacao": "sold"}, None, n_real),
        ("com_upstream", "loja", "resumo_da_loja", {"limite": 3}, valido, n_real),
    ]
    print(f"{'cenário':<14} {'tool':<32} {'caminho':<10} {'n':>4} {'p50 ms':>8} {'p95 ms':>8} {'média':>8}")
    for nome, servidor, tool, args, token, n in cenarios:
        cliente = {"x-customer-token": token} if token else {}
        direto = await medir(f"{RUNTIME}/{servidor}/mcp", {**servico, **cliente}, tool, args, n)
        via_gw = await medir(GATEWAY + ROTA, headers_do_hub(key, token), f"{servidor}-{tool}", args, n)
        via_ingress = await medir(INGRESS + ROTA, headers_do_hub(key, token), f"{servidor}-{tool}", args, n)
        rotulo_tool = f"{servidor}-{tool}"
        for rotulo, tempos in (("direto", direto), ("gateway", via_gw), ("ingress", via_ingress)):
            print(
                f"{nome:<14} {rotulo_tool:<32} {rotulo:<10} {n:>4} {_percentil(tempos, 50):>8.1f} "
                f"{_percentil(tempos, 95):>8.1f} {statistics.fmean(tempos):>8.1f}"
            )
        for rotulo, depois, antes in (("hop gw", via_gw, direto), ("hop borda", via_ingress, via_gw)):
            print(
                f"{nome:<14} {rotulo_tool:<32} {rotulo:<10} {'':>4} {_percentil(depois, 50) - _percentil(antes, 50):>+8.1f} "
                f"{_percentil(depois, 95) - _percentil(antes, 95):>+8.1f}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
