"""Teste de contrato (`make contract`): executa os `examples` de cada manifesto contra a API real.

Cada exemplo roda no executor do runtime, com a mesma semântica do runtime (validação,
montagem, erros, projeção), contra a base URL do domínio (padrão: a Petstore pública). O
resultado projetado é conferido contra `expect.status` e `expect.shape`.

A identidade não está sob teste aqui: o cliente de cada exemplo (`customer`) entra como
claims já verificados (`sub` e `cliente`), sem IdP. Fica fora do `make test` porque
depende de rede e de um sandbox público que muda sozinho.

Uso: python -m scripts.contrato [--catalog catalog] [--dominio loja]   (sai com 1 se algum falhar)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx
from jsonschema import Draft202012Validator

from domain_adapters.common.idempotency import Idempotencia
from domain_adapters.runtime.erros import FalhaDeTool, ToolError
from domain_adapters.runtime.executor import Executor
from domain_adapters.runtime.registro import construir_registro
from scripts._comum import RAIZ, carregar_env

BASES_PADRAO = {"PETSTORE_API": "https://petstore3.swagger.io/api/v3"}


class IdentidadeDeContrato:
    """Os claims do exemplo chegam prontos (JSON no lugar do token): sem IdP no contrato."""

    async def validar_claims(self, token: str | None) -> dict:
        return json.loads(token or "{}")


@dataclass
class Caso:
    dominio: str
    tool: str
    exemplo: str
    passou: bool
    detalhe: str
    ms: float


async def executar_contrato(
    catalog: Path,
    ambiente: Mapping[str, str],
    *,
    dominio: str | None = None,
    transporte: httpx.AsyncBaseTransport | None = None,
) -> list[Caso]:
    registro = construir_registro(catalog, ambiente)
    executor = Executor(registro, IdentidadeDeContrato(), Idempotencia(), transporte=transporte)
    casos: list[Caso] = []
    try:
        for (_, nome), compilada in sorted(registro.tools.items(), key=lambda i: (i[1].dominio.nome, i[0][1])):
            if dominio and compilada.dominio.nome != dominio:
                continue
            for exemplo in compilada.tool.doc.get("examples") or []:
                cliente = exemplo.get("customer")
                token = json.dumps({"sub": f"contrato-{cliente}", "cliente": cliente}) if cliente else None
                esperado = exemplo["expect"]
                inicio = time.perf_counter()
                try:
                    resultado = await executor.executar(compilada, dict(exemplo["input"]), token)
                    status, valor, detalhe = "ok", resultado.projecao.valor, json.dumps(resultado.projecao.estruturado, ensure_ascii=False)
                except (FalhaDeTool, ToolError) as exc:
                    status, valor, detalhe = "error", None, getattr(exc, "mensagem", str(exc))
                ms = (time.perf_counter() - inicio) * 1000
                if status != esperado["status"]:
                    casos.append(Caso(compilada.dominio.nome, nome, exemplo["name"], False,
                                      f"esperado {esperado['status']}, veio {status}: {detalhe[:160]}", ms))
                    continue
                erros = []
                if status == "ok" and esperado.get("shape"):
                    erros = [e.message for e in Draft202012Validator(esperado["shape"]).iter_errors(valor)]
                casos.append(Caso(compilada.dominio.nome, nome, exemplo["name"], not erros,
                                  f"shape: {'; '.join(erros[:2])}" if erros else f"{status}: {detalhe[:100]}", ms))
    finally:
        await executor.fechar()
    return casos


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--catalog", default=RAIZ / "catalog", type=Path)
    parser.add_argument("--dominio")
    args = parser.parse_args(argv)
    carregar_env()
    ambiente = {**BASES_PADRAO, **os.environ}
    casos = asyncio.run(executar_contrato(args.catalog, ambiente, dominio=args.dominio))
    for caso in casos:
        print(f"[{'OK' if caso.passou else 'FALHOU'}] {caso.dominio}/{caso.tool} · {caso.exemplo} "
              f"({caso.ms:.0f} ms) — {caso.detalhe}")
    falhas = [c for c in casos if not c.passou]
    print(f"\nCONTRATO {'OK' if not falhas else f'FALHOU ({len(falhas)})'}: {len(casos) - len(falhas)}/{len(casos)} exemplos")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
