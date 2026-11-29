"""App Starlette dos adaptadores de domínio: um mount /<servidor>/mcp por servidor MCP.

Monólito modular: cada domínio vive na sua pasta e só compartilha `common/`.
Só o gateway alcança este serviço (sem porta publicada no compose) e, mesmo
assim, toda rota exceto /healthz exige o token de serviço.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
from dataclasses import dataclass, field

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from domain_adapters.common.idempotency import Idempotencia
from domain_adapters.common.upstream import Upstream
from domain_adapters.loja.server import criar_servidor_loja, criar_servidor_loja_escrita

ROTAS_PUBLICAS = {"/healthz"}


@dataclass
class Config:
    service_token: str
    identity_secret: str
    petstore_base_url: str = "https://petstore3.swagger.io/api/v3"
    allowed_hosts: list[str] = field(default_factory=lambda: ["domain-adapters:*", "localhost:*", "127.0.0.1:*"])

    @classmethod
    def do_ambiente(cls) -> Config:
        faltando = [v for v in ("ADAPTERS_SERVICE_TOKEN", "IDENTITY_HMAC_SECRET") if not os.environ.get(v)]
        if faltando:
            raise RuntimeError(f"variáveis obrigatórias ausentes: {', '.join(faltando)}")
        extra = {}
        if os.environ.get("ADAPTERS_ALLOWED_HOSTS"):
            extra["allowed_hosts"] = [h.strip() for h in os.environ["ADAPTERS_ALLOWED_HOSTS"].split(",") if h.strip()]
        return cls(
            service_token=os.environ["ADAPTERS_SERVICE_TOKEN"],
            identity_secret=os.environ["IDENTITY_HMAC_SECRET"],
            petstore_base_url=os.environ.get("PETSTORE_BASE_URL", cls.petstore_base_url),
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


def criar_app(config: Config, petstore_transport: httpx.AsyncBaseTransport | None = None) -> ASGIApp:
    upstream = Upstream(config.petstore_base_url, transport=petstore_transport)
    # chave = nome do servidor no gateway; leitura e escrita em endpoints separados
    dominios: dict[str, MCPServer] = {
        "loja": criar_servidor_loja(upstream, config.identity_secret),
        "loja_escrita": criar_servidor_loja_escrita(upstream, config.identity_secret, Idempotencia()),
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
            for servidor in dominios.values():
                await pilha.enter_async_context(servidor.session_manager.run())
            pilha.push_async_callback(upstream.fechar)
            yield

    async def healthz(_request):
        return JSONResponse({"status": "ok", "dominios": sorted(dominios)})

    app = Starlette(routes=[Route("/healthz", healthz), *mounts], lifespan=lifespan)
    return AutenticacaoDeServico(app, config.service_token)


def app() -> ASGIApp:
    """Fábrica para o uvicorn: `uvicorn --factory domain_adapters.app:app`."""
    return criar_app(Config.do_ambiente())
