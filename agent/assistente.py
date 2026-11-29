"""Agente de exemplo: MCP client do Agent Hub + loop com LLM compatível com OpenAI.

- Conecta no gateway com dois headers: x-litellm-api-key (quem chama) e
  x-customer-token (de quem é o dado).
- Sem allow-list de nomes: usa o que o tools/list devolve. A política combina duas
  fontes: a anotação MCP (read_only_hint) e a política gerada do catálogo
  (gateway/politica_de_tools.yaml), defesa em profundidade para tools que cheguem sem
  anotação. Roda direto só se alguma fonte disser leitura e nenhuma disser escrita.
- Orçamento de passos e checagem mínima de proveniência dos números.

Uso: python -m agent.assistente "quantos pets estão vendidos?"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

SISTEMA = (
    "Você é o assistente da loja de pets. Responda em português, de forma curta. "
    "Use as tools para obter dados; nunca invente números. O cliente já está identificado "
    "pela sessão: não peça usuário, e-mail ou documento."
)
NUMERO = re.compile(r"\d+(?:[.,]\d+)*")


@dataclass
class ChamadaDeTool:
    id: str
    nome: str
    argumentos: dict[str, Any]


@dataclass
class RespostaDoLLM:
    texto: str | None
    chamadas: list[ChamadaDeTool] = field(default_factory=list)


class LLM(Protocol):
    async def responder(self, mensagens: list[dict], tools: list[dict]) -> RespostaDoLLM: ...


class HubMCP(Protocol):
    """O que o agente usa do MCP client (mcp.Client satisfaz)."""

    async def list_tools(self) -> Any: ...
    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...


@dataclass
class Execucao:
    nome: str
    argumentos: dict[str, Any]
    executada: bool
    resultado: str
    erro: bool = False  # chegou ao hub, mas a tool devolveu is_error (≠ negada pelo usuário)


@dataclass
class Resposta:
    texto: str
    alertas: list[str]
    execucoes: list[Execucao]
    passos: int


Confirmar = Callable[[str, dict[str, Any]], Awaitable[bool]]


async def negar_sempre(_nome: str, _argumentos: dict[str, Any]) -> bool:
    return False


def carregar_politica(caminho: Path) -> dict[str, str]:
    """Lê gateway/politica_de_tools.yaml: nome prefixado -> leitura|escrita. Sem arquivo, vazio."""
    import yaml

    if not caminho.is_file():
        return {}
    return dict((yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}).get("tools") or {})


def exige_confirmacao(tool: Any, politica: Mapping[str, str] | None = None) -> bool:
    fontes: list[bool] = []  # True = a fonte diz que é leitura
    anotacoes = getattr(tool, "annotations", None)
    if anotacoes is not None and anotacoes.read_only_hint is not None:
        fontes.append(anotacoes.read_only_hint)
    if politica and tool.name in politica:
        fontes.append(politica[tool.name] == "leitura")
    # sem fonte nenhuma, ou com fontes em desacordo: pede confirmação
    return not (fontes and all(fontes))


def _para_openai(tool: Any) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
        },
    }


def _texto_do_resultado(resultado: Any) -> str:
    if getattr(resultado, "structured_content", None) is not None:
        return json.dumps(resultado.structured_content, ensure_ascii=False)
    partes = [getattr(c, "text", "") for c in getattr(resultado, "content", []) or []]
    return "\n".join(p for p in partes if p)


def _variantes(numero: str) -> set[str]:
    """Formas equivalentes de um número ("1.234", "1234", "1,5" ~ "1.5")."""
    sem_milhar = numero.replace(".", "")
    return {numero, sem_milhar, numero.replace(",", "."), sem_milhar.replace(",", ".")}


def numeros_sem_origem(resposta: str, fontes: list[str]) -> list[str]:
    conhecidos: set[str] = set()
    for fonte in fontes:
        for numero in NUMERO.findall(fonte):
            conhecidos |= _variantes(numero)
    return [n for n in dict.fromkeys(NUMERO.findall(resposta)) if not (_variantes(n) & conhecidos)]


async def responder(
    pergunta: str,
    hub: HubMCP,
    llm: LLM,
    confirmar: Confirmar = negar_sempre,
    max_passos: int = 6,
    politica: Mapping[str, str] | None = None,
) -> Resposta:
    tools = {t.name: t for t in (await hub.list_tools()).tools}
    definicoes = [_para_openai(t) for t in tools.values()]
    mensagens: list[dict] = [{"role": "system", "content": SISTEMA}, {"role": "user", "content": pergunta}]
    execucoes: list[Execucao] = []
    alertas: list[str] = []

    for passo in range(1, max_passos + 1):
        saida = await llm.responder(mensagens, definicoes)
        if not saida.chamadas:
            texto = saida.texto or ""
            fontes = [pergunta, *(e.resultado for e in execucoes if e.executada)]
            for numero in numeros_sem_origem(texto, fontes):
                alertas.append(f"proveniência: o número {numero} não aparece em nenhum resultado de tool nem na pergunta")
            return Resposta(texto, alertas, execucoes, passo)

        mensagens.append({
            "role": "assistant",
            "content": saida.texto,
            "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.nome, "arguments": json.dumps(c.argumentos)}}
                for c in saida.chamadas
            ],
        })
        for chamada in saida.chamadas:
            tool = tools.get(chamada.nome)
            erro = False
            if tool is None:
                conteudo, executada = f"tool {chamada.nome!r} não existe", False
            elif exige_confirmacao(tool, politica) and not await confirmar(chamada.nome, chamada.argumentos):
                conteudo, executada = "execução não autorizada: o usuário não confirmou esta ação", False
            else:
                resultado = await hub.call_tool(chamada.nome, chamada.argumentos)
                erro = bool(getattr(resultado, "is_error", False))
                conteudo, executada = _texto_do_resultado(resultado), not erro
            execucoes.append(Execucao(chamada.nome, chamada.argumentos, executada, conteudo, erro))
            mensagens.append({"role": "tool", "tool_call_id": chamada.id, "content": conteudo})

    alertas.append(f"orçamento de {max_passos} passos esgotado antes de uma resposta final")
    return Resposta("Não consegui concluir dentro do orçamento de passos.", alertas, execucoes, max_passos)


class LLMOpenAI:
    """Qualquer API compatível com OpenAI (LLM_BASE_URL, LLM_API_KEY, LLM_MODEL)."""

    def __init__(self, base_url: str, api_key: str, modelo: str) -> None:
        from openai import AsyncOpenAI

        self._cliente = AsyncOpenAI(base_url=base_url, api_key=api_key)
        self._modelo = modelo

    async def responder(self, mensagens: list[dict], tools: list[dict]) -> RespostaDoLLM:
        r = await self._cliente.chat.completions.create(model=self._modelo, messages=mensagens, tools=tools or None)
        msg = r.choices[0].message
        chamadas = [
            ChamadaDeTool(c.id, c.function.name, json.loads(c.function.arguments or "{}")) for c in msg.tool_calls or []
        ]
        return RespostaDoLLM(msg.content, chamadas)


async def confirmar_no_terminal(nome: str, argumentos: dict[str, Any]) -> bool:
    if not sys.stdin.isatty():
        return False
    resposta = await asyncio.to_thread(
        input, f"\nA tool {nome} pode alterar dados. Argumentos: {json.dumps(argumentos, ensure_ascii=False)}\nExecutar? [s/N] "
    )
    return resposta.strip().lower() in {"s", "sim", "y", "yes"}


async def _main(argv: list[str] | None = None) -> int:
    from agent.conexao import conectar, headers_do_hub
    from scripts._comum import RAIZ, carregar_env, exigir, ler_key, url_mcp

    carregar_env()
    parser = argparse.ArgumentParser(description="agente de exemplo do Agent Hub")
    parser.add_argument("pergunta")
    parser.add_argument("--consumidor", default="assistente", help="de qual key (.keys/<consumidor>.key) usar")
    parser.add_argument("--max-passos", type=int, default=6)
    args = parser.parse_args(argv)
    exigir("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")

    from scripts._idp import ErroDeLogin, token_de_acesso, token_por_senha

    token = os.environ.get("AGENT_HUB_CUSTOMER_TOKEN")
    if not token:
        try:  # sessão do `make login PERFIL=assistente` (device flow)
            token = token_de_acesso("assistente")
        except ErroDeLogin:  # conveniência SÓ DE LAB: senha do usuário de teste do .env
            token = token_por_senha(os.environ.get("CUSTOMER_SUB", "theUser"))["access_token"]

    politica = carregar_politica(Path(os.environ.get("POLITICA_DE_TOOLS", RAIZ / "gateway" / "politica_de_tools.yaml")))
    llm = LLMOpenAI(os.environ["LLM_BASE_URL"], os.environ["LLM_API_KEY"], os.environ["LLM_MODEL"])
    async with conectar(url_mcp(args.consumidor), headers_do_hub(ler_key(args.consumidor), token)) as hub:
        resposta = await responder(args.pergunta, hub, llm, confirmar_no_terminal, args.max_passos, politica)
    print(resposta.texto)
    for execucao in resposta.execucoes:
        situacao = "executada" if execucao.executada else "ERRO na tool" if execucao.erro else "NÃO executada"
        print(f"  [{situacao}] {execucao.nome} {execucao.argumentos}")
    for alerta in resposta.alertas:
        print(f"  ALERTA: {alerta}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
