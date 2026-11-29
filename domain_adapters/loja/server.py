"""Domínio `loja` (nível 1): o que a spec OpenAPI sozinha não cobre.

- identidade do cliente vinda do token assinado (nunca de argumento);
- composição de chamadas (resumo_da_loja);
- escrita idempotente escopada por cliente (criar_pedido).

Leitura e escrita são dois servidores MCP, em endpoints separados (/loja/mcp e
/loja_escrita/mcp). O servidor de leitura do gateway aponta só para o primeiro:
nem um erro de configuração no gateway faz uma key de leitura alcançar uma escrita.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from domain_adapters.common.idempotency import ConflitoDeIdempotencia, EmAndamento, RegistroDeIdempotencia
from domain_adapters.common.identity import ValidadorDeToken, cliente_da_requisicao
from domain_adapters.common.upstream import NaoEncontrado, Upstream

LEITURA = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _id_do_pedido(cliente: str, chave: str) -> int:
    # Id determinístico por (cliente, chave): a Petstore não gera id sozinha.
    return int.from_bytes(hashlib.sha256(f"{cliente}:{chave}".encode()).digest()[:4], "big") % 2_000_000_000 + 1


INSTRUCOES = (
    "Ferramentas da loja para o cliente autenticado pelo header x-customer-token. "
    "O cliente nunca é informado por argumento."
)


def criar_servidor_loja(upstream: Upstream, identidade: ValidadorDeToken) -> MCPServer:
    """Só leitura: resumo_da_loja, meu_perfil e o prompt de atendimento."""
    mcp = MCPServer("loja", instructions=INSTRUCOES)

    @mcp.tool(
        title="Resumo da loja",
        description=(
            "Use para ter uma visão rápida da loja: estoque agregado por situação e uma amostra "
            "dos pets disponíveis. Retorna totais e no máximo `limite` pets (id, nome, categoria)."
        ),
        annotations=LEITURA,
    )
    async def resumo_da_loja(
        ctx: Context,
        limite: Annotated[int, Field(ge=1, le=20, description="Quantos pets disponíveis listar na amostra.")] = 5,
    ) -> dict[str, Any]:
        await cliente_da_requisicao(ctx, identidade)
        estoque = await upstream.get("/store/inventory")
        disponiveis = await upstream.get("/pet/findByStatus", status="available")
        amostra = [
            {"id": p.get("id"), "nome": p.get("name"), "categoria": (p.get("category") or {}).get("name")}
            for p in disponiveis[:limite]
        ]
        return {"estoque": estoque, "disponiveis": {"total": len(disponiveis), "amostra": amostra}}

    @mcp.tool(
        title="Meu perfil",
        description=(
            "Use quando o cliente perguntar sobre o próprio cadastro (nome, usuário, situação). "
            "O cliente vem do token da sessão; retorna só usuário, nome e situação do cadastro."
        ),
        annotations=LEITURA,
    )
    async def meu_perfil(ctx: Context) -> dict[str, Any]:
        cliente = await cliente_da_requisicao(ctx, identidade)
        try:
            usuario = await upstream.get(f"/user/{cliente}")
        except NaoEncontrado:
            raise ToolError("cadastro do cliente não encontrado") from None
        nome = " ".join(p for p in (usuario.get("firstName"), usuario.get("lastName")) if p)
        # allow-list explícita: senha, e-mail e telefone nunca saem daqui
        return {"usuario": usuario.get("username"), "nome": nome or None, "situacao": usuario.get("userStatus")}

    @mcp.prompt(
        name="atendimento_loja",
        description="Roteiro para um agente atender o cliente da loja usando as tools deste domínio.",
    )
    def atendimento_loja(objetivo: str = "tirar dúvidas sobre a loja") -> str:
        return (
            f"Você atende um cliente da loja. Objetivo: {objetivo}.\n"
            "1. Use meu_perfil para saber com quem está falando; nunca peça o usuário ao cliente.\n"
            "2. Use resumo_da_loja para estoque e pets disponíveis.\n"
            "3. Se você tiver a tool criar_pedido (servidor loja_escrita), confirme pet e quantidade "
            "com o cliente antes e gere uma idempotency_key nova."
        )

    return mcp


def criar_servidor_loja_escrita(
    upstream: Upstream, identidade: ValidadorDeToken, idempotencia: RegistroDeIdempotencia
) -> MCPServer:
    """Só escrita: criar_pedido. Exposto num endpoint próprio, para consumidores com access: write."""
    mcp = MCPServer("loja_escrita", instructions=INSTRUCOES)

    @mcp.tool(
        title="Criar pedido",
        description=(
            "Use para criar um pedido de compra de um pet para o cliente autenticado, só depois de "
            "confirmar com ele. Repetir com a mesma idempotency_key devolve o mesmo pedido (replay)."
        ),
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    async def criar_pedido(
        ctx: Context,
        pet_id: Annotated[int, Field(ge=1, description="Id do pet a comprar.")],
        quantidade: Annotated[int, Field(ge=1, le=10, description="Quantidade, de 1 a 10.")],
        idempotency_key: Annotated[
            str,
            Field(
                min_length=8,
                max_length=128,
                pattern=r"^[A-Za-z0-9_.:-]+$",
                description="Chave única da intenção de compra; reutilize-a ao repetir a mesma chamada.",
            ),
        ],
    ) -> dict[str, Any]:
        cliente = await cliente_da_requisicao(ctx, identidade)

        async def criar() -> dict[str, Any]:
            # Regra de negócio que a Petstore não aplica: só vende pet disponível.
            # Fica dentro da operação: o replay de um pedido já criado não é barrado,
            # e uma recusa não é memorizada (vale tentar de novo com a mesma chave).
            try:
                pet = await upstream.get(f"/pet/{pet_id}")
            except NaoEncontrado:
                raise ToolError(f"pet {pet_id} não existe") from None
            if pet.get("status") != "available":
                raise ToolError(f"pet {pet_id} não está disponível ({pet.get('status') or 'sem status'})")
            pedido = await upstream.post(
                "/store/order",
                {
                    "id": _id_do_pedido(cliente, idempotency_key),
                    "petId": pet_id,
                    "quantity": quantidade,
                    "shipDate": datetime.now(UTC).isoformat(timespec="seconds"),
                    "status": "placed",
                    "complete": False,
                },
            )
            return {
                "pedido_id": pedido.get("id"),
                "pet_id": pedido.get("petId"),
                "quantidade": pedido.get("quantity"),
                "situacao": pedido.get("status"),
            }

        argumentos = {"pet_id": pet_id, "quantidade": quantidade}
        try:
            resultado, replay = await idempotencia.executar(cliente, idempotency_key, argumentos, criar)
        except ConflitoDeIdempotencia:
            raise ToolError("idempotency_key já usada com outros argumentos; gere uma nova chave") from None
        except EmAndamento:
            raise ToolError("pedido com esta idempotency_key ainda em processamento; tente de novo em instantes") from None
        return {**resultado, "replay": replay}

    return mcp
