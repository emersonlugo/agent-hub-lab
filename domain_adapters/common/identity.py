"""Identidade do cliente: JWT do IdP (Keycloak no lab) no header x-customer-token.

O adaptador valida o token sozinho, com a chave pública do IdP (JWKS):
- só RS256: `alg` vem do cabeçalho, mas só é aceito o que está na lista (nada de
  `none` nem HS256 com a chave pública);
- `iss`, `aud`, `exp`, `iat` e `sub` obrigatórios; `aud` precisa ser o hub;
- o cliente da loja vem de um claim próprio (`cliente`), que o IdP preenche com um
  atributo que só o admin edita. Não usamos `preferred_username`: o IdP normaliza
  (theUser vira theuser) e o usuário poderia, em alguns IdPs, alterá-lo.

A identidade vem SEMPRE do token, nunca de argumento de tool: o agente não
consegue pedir dado de outro cliente trocando um parâmetro.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass

import httpx
import jwt
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

HEADER = "x-customer-token"
# Mensagem única para qualquer falha: não dizemos ao chamador se o token faltou,
# se a assinatura é falsa, se expirou ou se é de outra audiência.
MENSAGEM_GENERICA = "cliente não autenticado"
log = logging.getLogger(__name__)


class IdentidadeInvalida(Exception):
    pass


@dataclass(frozen=True)
class ConfigDeIdentidade:
    issuer: str
    jwks_url: str
    audience: str = "agent-hub"
    claim_cliente: str = "cliente"
    algoritmos: tuple[str, ...] = ("RS256",)
    folga_segundos: int = 30  # tolerância de relógio para exp/iat


class ValidadorDeToken:
    """Valida o JWT do cliente com o JWKS do IdP, em cache.

    O JWKS é buscado de novo quando o cache vence (`ttl_jwks`) ou quando chega um
    `kid` desconhecido (rotação de chave), mas no máximo uma vez a cada
    `intervalo_minimo` segundos: tokens com `kid` inventado não viram uma
    avalanche de requisições ao IdP. Se o IdP cair, as chaves em cache continuam
    valendo; sem chave, a validação falha (fecha, não abre).
    """

    def __init__(
        self,
        config: ConfigDeIdentidade,
        transport: httpx.AsyncBaseTransport | None = None,
        ttl_jwks: float = 600,
        intervalo_minimo: float = 30,
    ) -> None:
        self.config = config
        self._http = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(5.0))
        self._chaves: dict[str, jwt.PyJWK] = {}
        self._buscado_em: float | None = None
        self._ttl, self._intervalo = ttl_jwks, intervalo_minimo
        self._trava = asyncio.Lock()

    async def _buscar_jwks(self) -> None:
        self._buscado_em = time.monotonic()
        try:
            resposta = await self._http.get(self.config.jwks_url)
            resposta.raise_for_status()
            conjunto = jwt.PyJWKSet.from_dict(resposta.json())
        except (httpx.HTTPError, ValueError, jwt.PyJWTError):
            log.warning("JWKS indisponível em %s; mantendo %d chaves em cache", self.config.jwks_url, len(self._chaves))
            return
        self._chaves = {chave.key_id: chave for chave in conjunto.keys if chave.key_id}

    async def _chave(self, kid: str) -> jwt.PyJWK:
        def precisa_buscar() -> bool:
            if self._buscado_em is None:
                return True
            idade = time.monotonic() - self._buscado_em
            return idade >= self._ttl or (kid not in self._chaves and idade >= self._intervalo)

        if precisa_buscar():
            async with self._trava:
                if precisa_buscar():  # outra corrotina pode ter buscado enquanto esperávamos
                    await self._buscar_jwks()
        chave = self._chaves.get(kid)
        if chave is None:
            raise IdentidadeInvalida("kid desconhecido")
        return chave

    async def validar(self, token: str | None) -> str:
        """Devolve o cliente (claim configurado) ou levanta IdentidadeInvalida."""
        dados = await self.validar_claims(token)
        cliente = dados.get(self.config.claim_cliente)
        if not isinstance(cliente, str) or not cliente:
            raise IdentidadeInvalida(f"token sem o claim {self.config.claim_cliente!r}")
        return cliente

    async def validar_claims(self, token: str | None) -> dict:
        """Devolve os claims do token verificado (assinatura, iss, aud, exp) ou levanta IdentidadeInvalida.

        Não exige o claim do cliente: no Tool Runtime, cada manifesto diz quais claims usa
        ({token.<claim>}), e um claim ausente é recusado na montagem da requisição.
        """
        if not token:
            raise IdentidadeInvalida("token ausente")
        try:
            cabecalho = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise IdentidadeInvalida("token malformado") from exc
        if cabecalho.get("alg") not in self.config.algoritmos or not isinstance(cabecalho.get("kid"), str):
            raise IdentidadeInvalida("algoritmo ou kid não aceito")
        chave = await self._chave(cabecalho["kid"])
        try:
            dados = jwt.decode(
                token,
                chave.key,
                algorithms=list(self.config.algoritmos),
                audience=self.config.audience,
                issuer=self.config.issuer,
                leeway=self.config.folga_segundos,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise IdentidadeInvalida(type(exc).__name__) from exc
        return dados

    async def fechar(self) -> None:
        await self._http.aclose()


async def cliente_da_requisicao(ctx: Context, validador: ValidadorDeToken) -> str:
    """Extrai o cliente do header da requisição MCP; erro de tool genérico se falhar."""
    headers: Mapping[str, str] = ctx.headers or {}
    try:
        return await validador.validar(headers.get(HEADER))
    except IdentidadeInvalida as exc:
        log.info("token de cliente recusado: %s", exc)  # o motivo fica no log, nunca na resposta
        raise ToolError(MENSAGEM_GENERICA) from None
