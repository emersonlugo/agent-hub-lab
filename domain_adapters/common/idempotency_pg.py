"""Idempotência persistente em Postgres, segura entre réplicas do Tool Runtime.

Protocolo por (escopo, chave), em que o runtime passa como escopo (coluna `cliente`)
"<dominio>/<tool>/<sub do token>", cada passo uma instrução atômica (autocommit):
1. apaga o registro do escopo se ele expirou (concluído há mais que `ttl` ou
   em andamento há mais que `prazo`, ou seja, abandonado por uma réplica que caiu);
2. tenta reservar: INSERT ... estado 'em_andamento' ON CONFLICT DO NOTHING;
3. quem reservou executa a operação e grava 'concluido' com o resultado; se a
   operação falhar, apaga a reserva (a recusa não é memorizada);
4. quem não reservou lê o registro: impressão diferente -> conflito; concluído ->
   replay; em andamento -> EmAndamento (tente de novo).

Retomar uma reserva abandonada repete a operação. É seguro quando a API também é
idempotente pela chave (o manifesto repassa a chave com `idempotency.forward_header`);
a Petstore ignora esse header, então ali a retomada pode gravar o pedido de novo
(limitação do README).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from domain_adapters.common.idempotency import ConflitoDeIdempotencia, EmAndamento, impressao

DDL = """
CREATE TABLE IF NOT EXISTS {tabela} (
    cliente       text        NOT NULL,
    chave         text        NOT NULL,
    impressao     text        NOT NULL,
    estado        text        NOT NULL CHECK (estado IN ('em_andamento', 'concluido')),
    resultado     jsonb,
    atualizado_em timestamptz NOT NULL DEFAULT now(),
    expira_em     timestamptz NOT NULL,
    PRIMARY KEY (cliente, chave)
);
CREATE INDEX IF NOT EXISTS {indice} ON {tabela} (expira_em);
"""


class IdempotenciaPostgres:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        esquema: str = "public",
        ttl_segundos: int = 24 * 3600,
        prazo_segundos: int = 60,
    ) -> None:
        self._pool = pool
        self._tabela = sql.Identifier(esquema, "idempotencia")
        self._indice = sql.Identifier("idempotencia_expira_em")
        self._esquema = sql.Identifier(esquema)
        self._ttl = ttl_segundos
        self._prazo = prazo_segundos

    async def preparar(self) -> None:
        """Cria esquema e tabela se faltarem (idempotente; roda na partida)."""
        async with self._pool.connection() as conn:
            await conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(self._esquema))
            await conn.execute(sql.SQL(DDL).format(tabela=self._tabela, indice=self._indice))

    async def purgar(self) -> int:
        """Apaga registros expirados de todos os clientes; devolve quantos."""
        async with self._pool.connection() as conn:
            cursor = await conn.execute(sql.SQL("DELETE FROM {} WHERE expira_em < now()").format(self._tabela))
            return cursor.rowcount

    async def executar(
        self,
        cliente: str,
        chave: str,
        argumentos: dict[str, Any],
        operacao: Callable[[], Awaitable[dict[str, Any]]],
    ) -> tuple[dict[str, Any], bool]:
        digital = impressao(argumentos)
        t = self._tabela
        async with self._pool.connection() as conn:
            await conn.execute(
                sql.SQL("DELETE FROM {} WHERE cliente = %s AND chave = %s AND expira_em < now()").format(t),
                (cliente, chave),
            )
            reserva = await conn.execute(
                sql.SQL(
                    "INSERT INTO {} (cliente, chave, impressao, estado, expira_em) "
                    "VALUES (%s, %s, %s, 'em_andamento', now() + make_interval(secs => %s)) "
                    "ON CONFLICT (cliente, chave) DO NOTHING RETURNING 1"
                ).format(t),
                (cliente, chave, digital, self._prazo),
            )
            if await reserva.fetchone() is None:
                linha = await (
                    await conn.execute(
                        sql.SQL("SELECT impressao, estado, resultado FROM {} WHERE cliente = %s AND chave = %s").format(t),
                        (cliente, chave),
                    )
                ).fetchone()
                if linha is None:  # expirou entre os dois passos: a próxima tentativa reserva
                    raise EmAndamento(chave)
                if linha[0] != digital:
                    raise ConflitoDeIdempotencia(chave)
                if linha[1] == "concluido":
                    return linha[2], True
                raise EmAndamento(chave)

        # a operação roda fora da conexão: não segura o pool durante a chamada à origem
        try:
            resultado = await operacao()
        except BaseException:
            async with self._pool.connection() as conn:
                await conn.execute(
                    sql.SQL("DELETE FROM {} WHERE cliente = %s AND chave = %s AND estado = 'em_andamento'").format(t),
                    (cliente, chave),
                )
            raise
        async with self._pool.connection() as conn:
            await conn.execute(
                sql.SQL(
                    "UPDATE {} SET estado = 'concluido', resultado = %s, atualizado_em = now(), "
                    "expira_em = now() + make_interval(secs => %s) WHERE cliente = %s AND chave = %s"
                ).format(t),
                (Jsonb(resultado), self._ttl, cliente, chave),
            )
        return resultado, False
