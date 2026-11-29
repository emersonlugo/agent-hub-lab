"""Passo 6 (sucesso): projeção e limites da resposta (seção 4.3).

O valor projetado (`pick` em JMESPath, depois `max_items`) é o que o teste de contrato
confere. O resultado MCP é um objeto ("Decisões", D5): um dict projetado vai como está;
uma lista vai em `itens` e qualquer outro valor em `valor`. Se houve corte, o objeto
leva `truncated: true` e `omitidos`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import jmespath
from jmespath.parser import ParsedResult

from domain_adapters.runtime.erros import FalhaDeTool


@dataclass
class Projecao:
    valor: Any  # o JSON projetado (o que o `expect.shape` dos exemplos descreve)
    estruturado: dict[str, Any]  # o structuredContent do resultado MCP
    omitidos: int = 0
    bytes: int = 0
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def truncado(self) -> bool:
        return self.omitidos > 0


def serializar(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False, separators=(",", ":"))


def _envelope(valor: Any, omitidos: int, mensagem_vazia: str | None) -> dict[str, Any]:
    if isinstance(valor, dict):
        corpo = dict(valor)
    elif isinstance(valor, list):
        corpo = {"itens": valor}
    else:
        corpo = {"valor": valor}
    if mensagem_vazia and valor in (None, [], {}):
        corpo["mensagem"] = mensagem_vazia
    if omitidos:
        corpo |= {"truncated": True, "omitidos": omitidos}
    return corpo


def projetar(
    corpo: Any,
    pick: ParsedResult | None,
    max_items: int | None,
    max_bytes: int,
    mensagem_vazia: str | None = None,
) -> Projecao:
    valor = pick.search(corpo) if pick is not None else corpo
    omitidos = 0
    if isinstance(valor, list) and max_items and len(valor) > max_items:
        omitidos, valor = len(valor) - max_items, valor[:max_items]
    estruturado = _envelope(valor, omitidos, mensagem_vazia)
    tamanho = len(serializar(estruturado).encode())
    if tamanho > max_bytes:
        if not isinstance(valor, list):
            raise FalhaDeTool(
                f"a resposta da API passou do limite de {max_bytes} bytes; refine a consulta", "resposta_grande_demais"
            )
        # corta itens do fim até caber (busca binária no número de itens mantidos)
        baixo, alto = 0, len(valor)
        while baixo < alto:
            meio = (baixo + alto + 1) // 2
            candidato = _envelope(valor[:meio], omitidos + len(valor) - meio, mensagem_vazia)
            if len(serializar(candidato).encode()) <= max_bytes:
                baixo = meio
            else:
                alto = meio - 1
        omitidos += len(valor) - baixo
        valor = valor[:baixo]
        estruturado = _envelope(valor, omitidos, mensagem_vazia)
        tamanho = len(serializar(estruturado).encode())
    return Projecao(valor=valor, estruturado=estruturado, omitidos=omitidos, bytes=tamanho)


def compilar_pick(expressao: str | None) -> ParsedResult | None:
    return jmespath.compile(expressao) if expressao else None
