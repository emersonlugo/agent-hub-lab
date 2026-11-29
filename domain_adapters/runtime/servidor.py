"""MCP do Tool Runtime: um servidor de baixo nível do SDK, um endpoint por servidor do gateway.

Cada domínio vira `/<dominio>/mcp` (tools `read`) e, se tiver escritas,
`/<dominio>_escrita/mcp` (tools `write`). Um só `Server` do SDK atende todos: o
servidor vem do caminho da requisição, e as tools vêm do registro corrente. Por isso
a recarga troca as tools (e até os domínios) sem remontar rotas nem derrubar conexões.

Stateless e Streamable HTTP com resposta JSON: qualquer réplica atende qualquer chamada.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from domain_adapters.runtime.executor import Executor
from domain_adapters.runtime.registro import CatalogoRecusado, construir_registro

log = logging.getLogger(__name__)

INSTRUCOES = (
    "Tools do Agent Hub. Num domínio com identidade, o cliente vem do token da sessão "
    "(header x-customer-token) e nunca de argumento. Tools de escrita pedem confirmação "
    "do cliente e uma idempotency_key nova por intenção."
)


class Runtime:
    """O registro corrente, o executor e a recarga a quente."""

    def __init__(self, pasta: Path, executor: Executor, ambiente) -> None:
        self.pasta, self.executor, self.ambiente = pasta, executor, ambiente
        self.ultima_recarga: dict[str, Any] = {"resultado": "partida", "versao": executor.registro.versao, "em": time.time()}
        self._trava = asyncio.Lock()

    @property
    def registro(self):
        return self.executor.registro

    def recarregar(self) -> bool:
        """Relê o catálogo. Inválido: recusa e mantém o registro anterior. Devolve se trocou."""
        try:
            novo = construir_registro(self.pasta, self.ambiente)
        except CatalogoRecusado as exc:
            self.ultima_recarga = {"resultado": "recusada", "versao": self.registro.versao, "em": time.time(),
                                   "problemas": exc.problemas}
            self.executor.metricas.recarga("recusada")
            log.error("recarga recusada; o catálogo %s continua valendo:\n%s", self.registro.versao,
                      "\n".join(f"  - {p}" for p in exc.problemas))
            return False
        anterior = self.registro
        self.executor.registro = novo  # troca atômica: quem já começou termina com o anterior
        self.ultima_recarga = {"resultado": "aplicada", "versao": novo.versao, "em": time.time()}
        self.executor.metricas.recarga("aplicada")
        antes, depois = set(anterior.tools), set(novo.tools)
        log.info("recarga aplicada: catálogo %s -> %s (+%s, -%s)", anterior.versao, novo.versao,
                 sorted("/".join(t) for t in depois - antes), sorted("/".join(t) for t in antes - depois))
        return True

    async def recarregar_em_segundo_plano(self) -> bool:
        async with self._trava:  # dois SIGHUP seguidos não constroem dois registros ao mesmo tempo
            return await asyncio.to_thread(self.recarregar)

    def estado(self) -> dict[str, Any]:
        registro = self.registro
        return {
            "catalogo": registro.versao,
            "servidores": {s: [t.name for t in registro.listar(s)] for s in sorted(registro.servidores)},
            "ultima_recarga": self.ultima_recarga,
        }


class ServidorMcp:
    def __init__(self, runtime: Runtime, allowed_hosts: list[str]) -> None:
        self.runtime = runtime
        self.server = Server("agent-hub-tool-runtime", instructions=INSTRUCOES,
                             on_list_tools=self._listar, on_call_tool=self._chamar)
        self.gerenciador = StreamableHTTPSessionManager(
            app=self.server,
            stateless=True,
            json_response=True,
            security_settings=TransportSecuritySettings(
                enable_dns_rebinding_protection=True, allowed_hosts=allowed_hosts, allowed_origins=[]
            ),
        )

    @staticmethod
    def _servidor(ctx) -> str:
        return ctx.request.url.path.strip("/").split("/")[0]

    async def _listar(self, ctx, _params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=self.runtime.registro.listar(self._servidor(ctx)))

    async def _chamar(self, ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        return await self.runtime.executor.chamar(self._servidor(ctx), params.name, params.arguments, ctx.request.headers)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Endpoint ASGI de /<servidor>/mcp: 404 para servidor fora do registro corrente."""
        servidor = scope["path"].strip("/").split("/")[0]
        if servidor not in self.runtime.registro.servidores:
            resposta = JSONResponse({"erro": f"servidor MCP {servidor!r} não existe"}, status_code=404)
            return await resposta(scope, receive, send)
        await self.gerenciador.handle_request(scope, receive, send)
