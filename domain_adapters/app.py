"""App Starlette dos adaptadores de domínio: um mount /<servidor>/mcp por servidor MCP.

Monólito modular: cada domínio vive na sua pasta e só compartilha `common/`.
Só o gateway alcança este serviço (sem porta publicada no compose) e, mesmo
assim, toda rota exceto /healthz exige o token de serviço.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
from dataclasses import dataclass, field

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from domain_adapters.common.idempotency import Idempotencia, RegistroDeIdempotencia
from domain_adapters.common.identity import ConfigDeIdentidade, ValidadorDeToken
from domain_adapters.common.upstream import Upstream
from domain_adapters.loja.server import criar_servidor_loja, criar_servidor_loja_escrita

ROTAS_PUBLICAS = {"/healthz"}
INTERVALO_DE_PURGA = 3600  # segundos entre limpezas de registros de idempotência expirados
log = logging.getLogger(__name__)


@dataclass
class Config:
    service_token: str
    identidade: ConfigDeIdentidade
    petstore_base_url: str = "https://petstore3.swagger.io/api/v3"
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
        return cls(
            service_token=os.environ["ADAPTERS_SERVICE_TOKEN"],
            identidade=ConfigDeIdentidade(
                issuer=os.environ["IDENTITY_ISSUER"],
                jwks_url=os.environ["IDENTITY_JWKS_URL"],
                audience=os.environ.get("IDENTITY_AUDIENCE", "agent-hub"),
                claim_cliente=os.environ.get("IDENTITY_CLIENT_CLAIM", "cliente"),
            ),
            petstore_base_url=os.environ.get("PETSTORE_BASE_URL", cls.petstore_base_url),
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
    petstore_transport: httpx.AsyncBaseTransport | None = None,
    jwks_transport: httpx.AsyncBaseTransport | None = None,
) -> ASGIApp:
    upstream = Upstream(config.petstore_base_url, transport=petstore_transport)
    identidade = ValidadorDeToken(config.identidade, transport=jwks_transport)
    pool = None
    idempotencia: RegistroDeIdempotencia = Idempotencia()
    if config.database_url:
        from psycopg_pool import AsyncConnectionPool

        from domain_adapters.common.idempotency_pg import IdempotenciaPostgres

        # aberto no lifespan; aqui só é criado para os servidores já receberem a referência
        pool = AsyncConnectionPool(config.database_url, min_size=1, max_size=10, open=False, kwargs={"autocommit": True})
        idempotencia = IdempotenciaPostgres(pool)
    # chave = nome do servidor no gateway; leitura e escrita em endpoints separados
    dominios: dict[str, MCPServer] = {
        "loja": criar_servidor_loja(upstream, identidade),
        "loja_escrita": criar_servidor_loja_escrita(upstream, identidade, idempotencia),
    }
    seguranca = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=config.allowed_hosts,
        allowed_origins=[],
    )
    # streamable_http_app() precisa ser chamado antes de usar session_manager no lifespan
    mounts = [
        Mount(
            f"/{nome}",
            app=servidor.streamable_http_app(
                streamable_http_path="/mcp",
                stateless_http=True,
                json_response=True,
                transport_security=seguranca,
            ),
        )
        for nome, servidor in dominios.items()
    ]

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        async with contextlib.AsyncExitStack() as pilha:
            if pool is not None:
                await pool.open(wait=True, timeout=30)
                pilha.push_async_callback(pool.close)
                await idempotencia.preparar()
                tarefa = asyncio.create_task(_purgar_periodicamente(idempotencia))
                pilha.callback(tarefa.cancel)
            for servidor in dominios.values():
                await pilha.enter_async_context(servidor.session_manager.run())
            pilha.push_async_callback(upstream.fechar)
            pilha.push_async_callback(identidade.fechar)
            yield

    async def healthz(_request):
        return JSONResponse({
            "status": "ok",
            "dominios": sorted(dominios),
            "idempotencia": "postgres" if pool is not None else "memoria",
        })

    app = Starlette(routes=[Route("/healthz", healthz), *mounts], lifespan=lifespan)
    return AutenticacaoDeServico(app, config.service_token)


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
    return criar_app(Config.do_ambiente())
