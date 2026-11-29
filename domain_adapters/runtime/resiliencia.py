"""Isolamento por domínio: rate limit e circuit breaker, em memória e por réplica.

Simples de propósito:
- **rate limit**: token bucket com capacidade = `rateLimit.rps` do domain.yaml e reposição
  de `rps` fichas por segundo. Sem ficha, a chamada é recusada na hora (não enfileira).
  Com N réplicas, o limite efetivo é N × rps.
- **circuit breaker**: `limite` falhas seguidas da API do domínio (5xx, timeout ou erro de
  conexão, depois dos retries) abrem o circuito por `aberto_por` segundos. Aberto, as
  chamadas falham na hora, sem tocar na API. Passado o prazo, uma chamada de teste passa
  (meio-aberto): sucesso fecha, falha abre de novo.
"""

from __future__ import annotations

import time
from collections.abc import Callable


class LimiteDeTaxa:
    def __init__(self, rps: float, relogio: Callable[[], float] = time.monotonic) -> None:
        self.capacidade = max(1.0, float(rps))
        self.rps = float(rps)
        self._fichas = self.capacidade
        self._relogio = relogio
        self._ultimo = relogio()

    def permitir(self) -> bool:
        agora = self._relogio()
        self._fichas = min(self.capacidade, self._fichas + (agora - self._ultimo) * self.rps)
        self._ultimo = agora
        if self._fichas >= 1:
            self._fichas -= 1
            return True
        return False


class Disjuntor:
    FECHADO, ABERTO, MEIO_ABERTO = "fechado", "aberto", "meio_aberto"

    def __init__(self, limite: int = 5, aberto_por: float = 30.0, relogio: Callable[[], float] = time.monotonic) -> None:
        self.limite, self.aberto_por, self._relogio = limite, aberto_por, relogio
        self.falhas_seguidas = 0
        self._aberto_em: float | None = None
        self._teste_em_curso = False

    @property
    def estado(self) -> str:
        if self._aberto_em is None:
            return self.FECHADO
        return self.MEIO_ABERTO if self._relogio() - self._aberto_em >= self.aberto_por else self.ABERTO

    def permitir(self) -> bool:
        estado = self.estado
        if estado == self.FECHADO:
            return True
        if estado == self.MEIO_ABERTO and not self._teste_em_curso:
            self._teste_em_curso = True
            return True
        return False

    def sucesso(self) -> None:
        self.falhas_seguidas, self._aberto_em, self._teste_em_curso = 0, None, False

    def liberar(self) -> None:
        """A chamada de teste não terminou (cancelada): outra pode testar."""
        self._teste_em_curso = False

    def falha(self) -> None:
        self.falhas_seguidas += 1
        if self._teste_em_curso or self.falhas_seguidas >= self.limite:
            self._aberto_em, self._teste_em_curso = self._relogio(), False
