"""Passo 7: métricas e log estruturado por domínio e por tool.

- Log: uma linha JSON por tools/call (logger `agent_hub.tools`), com latência, status,
  HTTP da API, bytes, truncamento, replay e trace_id. Nunca leva argumentos nem resposta.
- Métricas: contadores e histograma em memória, expostos em /metrics no formato texto do
  Prometheus (atrás do token de serviço, como o resto do runtime).
"""

from __future__ import annotations

import json
import logging
import threading
from collections import defaultdict
from typing import Any

LOG = logging.getLogger("agent_hub.tools")
FAIXAS_MS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)


class Metricas:
    def __init__(self) -> None:
        self._trava = threading.Lock()
        self.chamadas: dict[tuple[str, str, str], int] = defaultdict(int)
        self.truncadas: dict[tuple[str, str], int] = defaultdict(int)
        self.bytes: dict[tuple[str, str], int] = defaultdict(int)
        self.faixas: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * (len(FAIXAS_MS) + 1))
        self.soma_ms: dict[tuple[str, str], float] = defaultdict(float)
        self.recargas: dict[str, int] = defaultdict(int)

    def registrar(self, dominio: str, tool: str, status: str, latencia_ms: float, tamanho: int, truncado: bool) -> None:
        with self._trava:
            self.chamadas[(dominio, tool, status)] += 1
            chave = (dominio, tool)
            self.bytes[chave] += tamanho
            self.soma_ms[chave] += latencia_ms
            if truncado:
                self.truncadas[chave] += 1
            faixa = next((i for i, limite in enumerate(FAIXAS_MS) if latencia_ms <= limite), len(FAIXAS_MS))
            self.faixas[chave][faixa] += 1

    def recarga(self, resultado: str) -> None:
        with self._trava:
            self.recargas[resultado] += 1

    def prometheus(self) -> str:
        r = lambda d, t: f'dominio="{d}",tool="{t}"'  # noqa: E731
        linhas = ["# TYPE agenthub_tool_calls_total counter"]
        with self._trava:
            linhas += [f'agenthub_tool_calls_total{{{r(d, t)},status="{s}"}} {n}' for (d, t, s), n in sorted(self.chamadas.items())]
            linhas.append("# TYPE agenthub_tool_truncated_total counter")
            linhas += [f"agenthub_tool_truncated_total{{{r(d, t)}}} {n}" for (d, t), n in sorted(self.truncadas.items())]
            linhas.append("# TYPE agenthub_tool_response_bytes_total counter")
            linhas += [f"agenthub_tool_response_bytes_total{{{r(d, t)}}} {n}" for (d, t), n in sorted(self.bytes.items())]
            linhas.append("# TYPE agenthub_tool_latency_ms histogram")
            for (d, t), contagens in sorted(self.faixas.items()):
                acumulado = 0
                for limite, n in zip([*FAIXAS_MS, "+Inf"], contagens, strict=True):
                    acumulado += n
                    linhas.append(f'agenthub_tool_latency_ms_bucket{{{r(d, t)},le="{limite}"}} {acumulado}')
                linhas.append(f"agenthub_tool_latency_ms_sum{{{r(d, t)}}} {self.soma_ms[(d, t)]:.1f}")
                linhas.append(f"agenthub_tool_latency_ms_count{{{r(d, t)}}} {acumulado}")
            linhas.append("# TYPE agenthub_catalog_reloads_total counter")
            linhas += [f'agenthub_catalog_reloads_total{{resultado="{k}"}} {n}' for k, n in sorted(self.recargas.items())]
        return "\n".join(linhas) + "\n"


def log_da_chamada(**campos: Any) -> None:
    LOG.info(json.dumps({"evento": "tools/call", **campos}, ensure_ascii=False, default=str))
