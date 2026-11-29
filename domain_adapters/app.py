"""App Starlette do Tool Runtime (serviço `domain-adapters`).

Carrega o catálogo (catalog/domains) e expõe cada domínio como MCP server em
`/<dominio>/mcp`, mais `/<dominio>_escrita/mcp` para as escritas. Só o gateway
alcança este serviço (sem porta publicada no compose) e, mesmo assim, toda rota
exceto /healthz exige o token de serviço.

Recarga a quente: SIGHUP (`make reload`) relê o catálogo; um catálogo inválido é
recusado e o anterior continua valendo.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import signal
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from domain_adapters.common.idempotency import Idempotencia, RegistroDeIdempotencia
from domain_adapters.common.identity import ConfigDeIdentidade, ValidadorDeToken
from domain_adapters.runtime.executor import Executor
from domain_adapters.runtime.registro import construir_registro
from domain_adapters.runtime.servidor import Runtime, ServidorMcp

ROTAS_PUBLICAS = {"/healthz"}
INTERVALO_DE_PURGA = 3600  # segundos entre limpezas de registros de idempotência expirados
PREFIXO_DE_SEGREDO = "AGENTHUB_SECRET_"  # {secret.NOME} <- variável AGENTHUB_SECRET_NOME
RAIZ = Path(__file__).resolve().parent.parent
log = logging.getLogger(__name__)


@dataclass
class Config:
    service_token: str
    identidade: ConfigDeIdentidade | None
    catalog_dir: Path = RAIZ / "catalog"
    # variáveis que os manifestos leem ({env.<baseUrlEnv>}); padrão: o ambiente do processo
    ambiente: Mapping[str, str] = field(default_factory=lambda: os.environ)
    segredos: Mapping[str, str] = field(default_factory=dict, repr=False)
    # sem URL, a idempotência fica em memória (testes); no compose é sempre Postgres
    database_url: str | None = None
    allowed_hosts: list[str] = field(default_factory=lambda: ["domain-adapters:*", "localhost:*", "127.0.0.1:*"])

    @classmethod
    def do_ambiente(cls) -> Config:
        obrigatorias = ("ADAPTERS_SERVICE_TOKEN", "IDENTITY_ISSUER", "IDENTITY_JWKS_URL")
        faltando = [v for v in obrigatorias if not os.environ.get(v)]
        if faltando:
            raise RuntimeError(f"variáveis obrigatórias ausentes: {', '.join(faltando)}")
        extra = {}
        if os.environ.get("ADAPTERS_ALLOWED_HOSTS"):
            extra["allowed_hosts"] = [h.strip() for h in os.environ["ADAPTERS_ALLOWED_HOSTS"].split(",") if h.strip()]
        if os.environ.get("CATALOG_DIR"):
            extra["catalog_dir"] = Path(os.environ["CATALOG_DIR"])
        return cls(
            service_token=os.environ["ADAPTERS_SERVICE_TOKEN"],
            identidade=ConfigDeIdentidade(
                issuer=os.environ["IDENTITY_ISSUER"],
                jwks_url=os.environ["IDENTITY_JWKS_URL"],
                audience=os.environ.get("IDENTITY_AUDIENCE", "agent-hub"),
                claim_cliente=os.environ.get("IDENTITY_CLIENT_CLAIM", "cliente"),
            ),
            segredos={k.removeprefix(PREFIXO_DE_SEGREDO): v for k, v in os.environ.items() if k.startswith(PREFIXO_DE_SEGREDO)},
            database_url=os.environ.get("ADAPTERS_DATABASE_URL") or None,
            **extra,
        )


class AutenticacaoDeServico:
    """Middleware ASGI: exige `Authorization: Bearer <ADAPTERS_SERVICE_TOKEN>`."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.esperado = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in ROTAS_PUBLICAS:
            return await self.app(scope, receive, send)
        recebido = dict(scope["headers"]).get(b"authorization", b"")
        if not hmac.compare_digest(recebido, self.esperado):
            corpo = json.dumps({"erro": "token de serviço ausente ou inválido"}).encode()
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")],
            })
            await send({"type": "http.response.body", "body": corpo})
            return
        await self.app(scope, receive, send)


def criar_app(
    config: Config,
    api_transport: httpx.AsyncBaseTransport | None = None,
    jwks_transport: httpx.AsyncBaseTransport | None = None,
) -> AutenticacaoDeServico:
    """Monta o runtime. Um catálogo inválido na partida impede o serviço de subir."""
    registro = construir_registro(config.catalog_dir, config.ambiente)
    identidade = ValidadorDeToken(config.identidade, transport=jwks_transport) if config.identidade else None
    pool = None
    idempotencia: RegistroDeIdempotencia = Idempotencia()
    if config.database_url:
        from psycopg_pool import AsyncConnectionPool

        from domain_adapters.common.idempotency_pg import IdempotenciaPostgres

        # aberto no lifespan; aqui só é criado para o executor já receber a referência
        pool = AsyncConnectionPool(config.database_url, min_size=1, max_size=10, open=False, kwargs={"autocommit": True})
        idempotencia = IdempotenciaPostgres(pool)
    executor = Executor(registro, identidade, idempotencia, transporte=api_transport, segredos=config.segredos)
    runtime = Runtime(config.catalog_dir, executor, config.ambiente)
    mcp = ServidorMcp(runtime, config.allowed_hosts)

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        async with contextlib.AsyncExitStack() as pilha:
            if pool is not None:
                await pool.open(wait=True, timeout=30)
                pilha.push_async_callback(pool.close)
                await idempotencia.preparar()
                tarefa = asyncio.create_task(_purgar_periodicamente(idempotencia))
                pilha.callback(tarefa.cancel)
            await pilha.enter_async_context(mcp.gerenciador.run())
            pilha.push_async_callback(executor.fechar)
            if identidade is not None:
                pilha.push_async_callback(identidade.fechar)
            _instalar_sighup(runtime, pilha)
            yield

    async def healthz(_request):
        return JSONResponse({
            "status": "ok",
            "idempotencia": "postgres" if pool is not None else "memoria",
            **runtime.estado(),
        })

    async def metrics(_request):
        return PlainTextResponse(executor.metricas.prometheus(), media_type="text/plain; version=0.0.4")

    app = Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/metrics", metrics),
            Route("/{servidor}/mcp", mcp, methods=["GET", "POST", "DELETE"]),
        ],
        lifespan=lifespan,
    )
    protegido = AutenticacaoDeServico(app, config.service_token)
    protegido.runtime = runtime  # testes e diagnóstico: runtime.recarregar()
    return protegido


def _instalar_sighup(runtime: Runtime, pilha: contextlib.AsyncExitStack) -> None:
    """SIGHUP -> recarga. Fora da thread principal (testes), não há sinal: tudo bem."""
    laco = asyncio.get_running_loop()
    try:
        laco.add_signal_handler(signal.SIGHUP, lambda: asyncio.ensure_future(runtime.recarregar_em_segundo_plano()))
    except (NotImplementedError, RuntimeError, ValueError, AttributeError):
        return
    pilha.callback(laco.remove_signal_handler, signal.SIGHUP)


async def _purgar_periodicamente(idempotencia) -> None:
    while True:
        try:
            removidos = await idempotencia.purgar()
            if removidos:
                log.info("idempotência: %d registros expirados removidos", removidos)
        except Exception:  # a limpeza nunca derruba o serviço
            log.exception("falha ao purgar registros de idempotência")
        await asyncio.sleep(INTERVALO_DE_PURGA)


def app() -> ASGIApp:
    """Fábrica para o uvicorn: `uvicorn --factory domain_adapters.app:app`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    return criar_app(Config.do_ambiente())
