"""Loop do agente com LLM roteirizado e hub MCP falso (offline)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations

from agent.assistente import (
    ChamadaDeTool,
    RespostaDoLLM,
    carregar_politica,
    exige_confirmacao,
    numeros_sem_origem,
    responder,
)

from .conftest import RAIZ

LEITURA = ToolAnnotations(read_only_hint=True)
ESCRITA = ToolAnnotations(read_only_hint=False)
ESQUEMA = {"type": "object", "properties": {}}


class HubFalso:
    def __init__(self) -> None:
        self.tools = [
            Tool(name="catalogo-listar_pets_por_status", description="lista", input_schema=ESQUEMA),  # nível 0: sem anotação
            Tool(name="loja-resumo_da_loja", description="resumo", input_schema=ESQUEMA, annotations=LEITURA),
            Tool(name="loja_escrita-criar_pedido", description="pedido", input_schema=ESQUEMA, annotations=ESCRITA),
        ]
        self.chamadas: list[str] = []

    async def list_tools(self):
        return SimpleNamespace(tools=self.tools)

    async def call_tool(self, name, arguments=None):
        self.chamadas.append(name)
        dados = {
            "loja-resumo_da_loja": {"estoque": {"sold": 3, "available": 7}},
            "loja_escrita-criar_pedido": {"pedido_id": 99, "replay": False},
            "catalogo-listar_pets_por_status": [{"id": 1}],
        }[name]
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(dados))], is_error=False)


class LLMRoteirizado:
    def __init__(self, roteiro: list[RespostaDoLLM]) -> None:
        self.roteiro = list(roteiro)
        self.mensagens_vistas: list[list[dict]] = []

    async def responder(self, mensagens, tools):
        self.mensagens_vistas.append(list(mensagens))
        return self.roteiro.pop(0)


def _chamada(nome: str, **args) -> RespostaDoLLM:
    return RespostaDoLLM(None, [ChamadaDeTool(f"c-{nome}", nome, args)])


@pytest.mark.anyio
async def test_alerta_numero_inventado():
    hub = HubFalso()
    llm = LLMRoteirizado([_chamada("loja-resumo_da_loja"), RespostaDoLLM("Há 3 vendidos e 42 pendentes.")])
    resposta = await responder("quantos pets estão vendidos?", hub, llm)
    assert hub.chamadas == ["loja-resumo_da_loja"]  # leitura anotada: sem confirmação
    assert len(resposta.alertas) == 1 and "42" in resposta.alertas[0]


@pytest.mark.anyio
async def test_sem_alerta_quando_numeros_tem_origem():
    llm = LLMRoteirizado([_chamada("loja-resumo_da_loja"), RespostaDoLLM("São 3 vendidos e 7 disponíveis.")])
    resposta = await responder("quantos?", HubFalso(), llm)
    assert resposta.alertas == []


@pytest.mark.anyio
async def test_escrita_nao_executa_sem_confirmacao():
    hub = HubFalso()
    llm = LLMRoteirizado([
        _chamada("loja_escrita-criar_pedido", pet_id=1, quantidade=1, idempotency_key="abc-12345"),
        RespostaDoLLM("Não criei o pedido porque você não confirmou."),
    ])
    resposta = await responder("compre o pet 1", hub, llm)  # confirmar padrão: nega
    assert "loja_escrita-criar_pedido" not in hub.chamadas
    assert resposta.execucoes[0].executada is False
    retorno_ao_llm = llm.mensagens_vistas[1][-1]
    assert retorno_ao_llm["role"] == "tool" and "não confirmou" in retorno_ao_llm["content"]


@pytest.mark.anyio
async def test_escrita_executa_com_confirmacao():
    hub = HubFalso()
    pedidos_confirmados = []

    async def confirmar(nome, argumentos):
        pedidos_confirmados.append(nome)
        return True

    llm = LLMRoteirizado([_chamada("loja_escrita-criar_pedido", pet_id=1), RespostaDoLLM("Pedido 99 criado.")])
    resposta = await responder("compre o pet 1", hub, llm, confirmar)
    assert pedidos_confirmados == ["loja_escrita-criar_pedido"] and hub.chamadas == ["loja_escrita-criar_pedido"]
    assert resposta.alertas == []


@pytest.mark.anyio
async def test_tool_sem_anotacao_tambem_exige_confirmacao():
    # Tools de nível 0 chegam sem annotations do LiteLLM: a política é conservadora.
    hub = HubFalso()
    llm = LLMRoteirizado([_chamada("catalogo-listar_pets_por_status", status="sold"), RespostaDoLLM("ok")])
    resposta = await responder("liste", hub, llm)
    assert hub.chamadas == [] and resposta.execucoes[0].executada is False


@pytest.mark.anyio
async def test_politica_do_catalogo_libera_leitura_sem_anotacao():
    # nível 0: sem annotation, mas o catálogo garante que é GET
    hub = HubFalso()
    politica = {"catalogo-listar_pets_por_status": "leitura"}
    llm = LLMRoteirizado([_chamada("catalogo-listar_pets_por_status", status="sold"), RespostaDoLLM("ok")])
    resposta = await responder("liste", hub, llm, politica=politica)
    assert hub.chamadas == ["catalogo-listar_pets_por_status"] and resposta.execucoes[0].executada is True


@pytest.mark.parametrize(
    ("anotacoes", "na_politica", "pede"),
    [
        (None, None, True),  # nenhuma fonte
        (None, "leitura", False),  # só a política, leitura
        (None, "escrita", True),
        (LEITURA, None, False),  # só a anotação
        (ESCRITA, None, True),
        (LEITURA, "escrita", True),  # fontes em desacordo: vence a cautela
        (ESCRITA, "leitura", True),
        (LEITURA, "leitura", False),
    ],
)
def test_exige_confirmacao_combina_anotacao_e_politica(anotacoes, na_politica, pede):
    tool = Tool(name="x-y", description="d", input_schema=ESQUEMA, annotations=anotacoes)
    politica = {"x-y": na_politica} if na_politica else {"outra-tool": "leitura"}
    assert exige_confirmacao(tool, politica) is pede


def test_politica_gerada_cobre_o_nivel_0():
    politica = carregar_politica(RAIZ / "gateway" / "politica_de_tools.yaml")
    assert politica["catalogo-consultar_estoque"] == "leitura"
    assert politica["loja_escrita-criar_pedido"] == "escrita"
    assert carregar_politica(RAIZ / "nao-existe.yaml") == {}


@pytest.mark.anyio
async def test_erro_da_tool_nao_e_confundido_com_negacao():
    hub = HubFalso()

    async def falhar(name, arguments=None):
        hub.chamadas.append(name)
        return CallToolResult(content=[TextContent(type="text", text="origem respondeu 500")], is_error=True)

    hub.call_tool = falhar
    llm = LLMRoteirizado([_chamada("loja-resumo_da_loja"), RespostaDoLLM("A loja está indisponível.")])
    resposta = await responder("quantos?", hub, llm)
    execucao = resposta.execucoes[0]
    assert hub.chamadas == ["loja-resumo_da_loja"]
    assert execucao.executada is False and execucao.erro is True


@pytest.mark.anyio
async def test_orcamento_de_passos():
    llm = LLMRoteirizado([_chamada("loja-resumo_da_loja")] * 3)
    resposta = await responder("loop", HubFalso(), llm, max_passos=3)
    assert resposta.passos == 3 and "orçamento" in resposta.alertas[0]


def test_numeros_equivalentes_nao_alertam():
    assert numeros_sem_origem("Total: 1.234 e 1,5", ['{"total": 1234, "media": 1.5}']) == []
