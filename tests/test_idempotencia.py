"""Idempotência: o mesmo contrato nas duas implementações (memória e Postgres).

Os casos com Postgres são de integração: rodam com `make test-integracao`, dentro da
rede do compose, contra o banco `adaptadores`, cada teste num esquema descartável.
Sem ADAPTERS_TEST_DATABASE_URL, são pulados (o `make test` continua offline).
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from psycopg import sql

from domain_adapters.common.idempotency import ConflitoDeIdempotencia, EmAndamento, Idempotencia, impressao

URL = os.environ.get("ADAPTERS_TEST_DATABASE_URL")
integracao = pytest.mark.skipif(not URL, reason="defina ADAPTERS_TEST_DATABASE_URL (make test-integracao)")


class Contador:
    """Operação falsa: conta quantas vezes a origem foi chamada."""

    def __init__(self, atraso: float = 0.0, falhar: bool = False) -> None:
        self.chamadas, self.atraso, self.falhar = 0, atraso, falhar

    async def __call__(self) -> dict:
        self.chamadas += 1
        await asyncio.sleep(self.atraso)
        if self.falhar:
            raise RuntimeError("origem fora do ar")
        return {"pedido_id": 42, "n": self.chamadas}


@pytest.fixture
async def postgres():
    """Fábrica de IdempotenciaPostgres num esquema descartável; cada chamada = uma 'réplica'."""
    from psycopg_pool import AsyncConnectionPool

    from domain_adapters.common.idempotency_pg import IdempotenciaPostgres

    esquema = f"teste_{uuid.uuid4().hex[:12]}"
    pools: list[AsyncConnectionPool] = []

    async def nova_replica(**opcoes) -> IdempotenciaPostgres:
        pool = AsyncConnectionPool(URL, min_size=1, max_size=4, open=False, kwargs={"autocommit": True})
        await pool.open(wait=True, timeout=10)
        pools.append(pool)
        registro = IdempotenciaPostgres(pool, esquema=esquema, **opcoes)
        await registro.preparar()
        return registro

    yield nova_replica
    if pools:
        async with pools[0].connection() as conn:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{esquema}" CASCADE')
    for pool in pools:
        await pool.close()


@pytest.fixture(params=["memoria", pytest.param("postgres", marks=[pytest.mark.integracao, integracao])])
async def registro(request, postgres):
    # `postgres` só abre conexão quando chamado: no caso "memoria" ele não toca a rede
    if request.param == "memoria":
        return Idempotencia()
    return await postgres()


@pytest.mark.anyio
async def test_replay_devolve_o_mesmo_resultado_sem_chamar_a_origem(registro):
    origem = Contador()
    primeiro = await registro.executar("ana", "chave-0001", {"pet_id": 1}, origem)
    repetido = await registro.executar("ana", "chave-0001", {"pet_id": 1}, origem)
    assert primeiro == ({"pedido_id": 42, "n": 1}, False)
    assert repetido == ({"pedido_id": 42, "n": 1}, True)
    assert origem.chamadas == 1


@pytest.mark.anyio
async def test_mesma_chave_com_outros_argumentos_e_conflito(registro):
    await registro.executar("ana", "chave-0002", {"pet_id": 1}, Contador())
    with pytest.raises(ConflitoDeIdempotencia):
        await registro.executar("ana", "chave-0002", {"pet_id": 2}, Contador())


@pytest.mark.anyio
async def test_escopo_por_cliente(registro):
    origem = Contador()
    await registro.executar("ana", "chave-0003", {"pet_id": 1}, origem)
    _, replay = await registro.executar("bia", "chave-0003", {"pet_id": 1}, origem)
    assert replay is False and origem.chamadas == 2


@pytest.mark.anyio
async def test_falha_nao_e_memorizada(registro):
    with pytest.raises(RuntimeError):
        await registro.executar("ana", "chave-0004", {"pet_id": 1}, Contador(falhar=True))
    resultado, replay = await registro.executar("ana", "chave-0004", {"pet_id": 1}, Contador())
    assert replay is False and resultado["pedido_id"] == 42


@pytest.mark.integracao
@integracao
@pytest.mark.anyio
async def test_sobrevive_ao_reinicio_do_adaptador(postgres):
    antes = await postgres()
    await antes.executar("ana", "chave-0005", {"pet_id": 1}, Contador())
    depois = await postgres()  # outro pool = processo novo depois do restart
    origem = Contador()
    resultado, replay = await depois.executar("ana", "chave-0005", {"pet_id": 1}, origem)
    assert replay is True and resultado["pedido_id"] == 42 and origem.chamadas == 0


@pytest.mark.integracao
@integracao
@pytest.mark.anyio
async def test_duas_replicas_simultaneas_chamam_a_origem_uma_vez(postgres):
    replica_a, replica_b = await postgres(), await postgres()
    origem = Contador(atraso=0.3)
    resultados = await asyncio.gather(
        replica_a.executar("ana", "chave-0006", {"pet_id": 1}, origem),
        replica_b.executar("ana", "chave-0006", {"pet_id": 1}, origem),
        return_exceptions=True,
    )
    assert origem.chamadas == 1
    sucesso = [r for r in resultados if isinstance(r, tuple)]
    em_andamento = [r for r in resultados if isinstance(r, EmAndamento)]
    assert len(sucesso) == 1 and len(em_andamento) == 1, resultados
    # depois que a primeira termina, a outra réplica recebe o replay
    resultado, replay = await replica_b.executar("ana", "chave-0006", {"pet_id": 1}, origem)
    assert replay is True and origem.chamadas == 1


@pytest.mark.integracao
@integracao
@pytest.mark.anyio
async def test_registros_expiram_e_reserva_abandonada_e_retomada(postgres):
    registro = await postgres(ttl_segundos=1, prazo_segundos=1)
    origem = Contador()
    await registro.executar("ana", "chave-0007", {"pet_id": 1}, origem)
    await asyncio.sleep(1.2)
    _, replay = await registro.executar("ana", "chave-0007", {"pet_id": 1}, origem)
    assert replay is False and origem.chamadas == 2  # expirou: vale como chave nova

    # reserva abandonada: a réplica caiu no meio, sem concluir nem apagar a linha
    async with registro._pool.connection() as conn:
        await conn.execute(
            sql.SQL(
                "INSERT INTO {} (cliente, chave, impressao, estado, expira_em) "
                "VALUES ('ana', 'chave-0008', %s, 'em_andamento', now() + interval '1 second')"
            ).format(registro._tabela),
            (impressao({"pet_id": 1}),),
        )
    with pytest.raises(EmAndamento):  # dentro do prazo, a reserva ainda vale
        await registro.executar("ana", "chave-0008", {"pet_id": 1}, Contador())
    await asyncio.sleep(1.2)
    _, replay = await registro.executar("ana", "chave-0008", {"pet_id": 1}, Contador())
    assert replay is False  # passou do prazo: a reserva abandonada foi retomada
    assert await registro.purgar() >= 1  # a chave-0007 (TTL de 1 s) já venceu e é removida


@pytest.mark.integracao
@integracao
@pytest.mark.anyio
async def test_cancelamento_libera_a_reserva(postgres):
    registro = await postgres()
    travada = asyncio.ensure_future(registro.executar("ana", "chave-0009", {"pet_id": 1}, Contador(atraso=30)))
    await asyncio.sleep(0.3)
    travada.cancel()
    await asyncio.wait([travada])
    assert travada.cancelled()
    _, replay = await registro.executar("ana", "chave-0009", {"pet_id": 1}, Contador())
    assert replay is False  # a reserva do cancelado foi apagada: não sobra EmAndamento
