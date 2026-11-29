"""Semântica de execução (seção 5 da especificação), em ordem fixa:

1. o token de serviço do gateway já foi validado pelo middleware do app;
2. argumentos contra o `input` (com defaults);
3. identidade: num domínio `customer-token-required`, o token do cliente é verificado em
   TODA tool, use ela {token.*} ou não ("Decisões", D6);
   (isolamento) rate limit do domínio;
4. em `write`, idempotência por (domínio, tool, sub, chave): replay devolve o salvo;
5. monta a requisição (4.2) e chama a API com timeout; `retries` só em read, e só para
   5xx ou timeout; circuit breaker do domínio;
6. mapeia erros (4.4) ou aplica `response` (4.3);
7. métricas e log por domínio e tool.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
import mcp_types as types

from domain_adapters.common.idempotency import ConflitoDeIdempotencia, EmAndamento, Idempotencia, RegistroDeIdempotencia
from domain_adapters.common.identity import HEADER, MENSAGEM_GENERICA, IdentidadeInvalida, ValidadorDeToken
from domain_adapters.runtime.erros import FalhaDeTool, ToolError, mensagem_de_erro_http
from domain_adapters.runtime.handlers import ClienteVerificado, ContextoDoHandler, HttpDoDominio
from domain_adapters.runtime.montagem import ClaimAusente, Requisicao, montar
from domain_adapters.runtime.observabilidade import Metricas, log_da_chamada
from domain_adapters.runtime.registro import Registro, ToolCompilada
from domain_adapters.runtime.resiliencia import Disjuntor, LimiteDeTaxa
from domain_adapters.runtime.resposta import Projecao, projetar, serializar
from domain_adapters.runtime.validacao import validar

TIMEOUT_PADRAO_MS = 3000
MAX_BYTES_PADRAO = 65536
MAX_BYTES_DA_API = 8 * 1024 * 1024  # corpo bruto acima disso nem é lido como JSON
log = logging.getLogger(__name__)


@dataclass
class Resultado:
    projecao: Projecao
    replay: bool = False
    http_status: int | None = None
    tentativas: int = 0


@dataclass
class _EstadoDoDominio:
    limite: LimiteDeTaxa | None
    disjuntor: Disjuntor
    rps: float | None


class Executor:
    def __init__(
        self,
        registro: Registro,
        identidade: ValidadorDeToken | None = None,
        idempotencia: RegistroDeIdempotencia | None = None,
        *,
        transporte: httpx.AsyncBaseTransport | None = None,
        segredos: Mapping[str, str] | None = None,
        metricas: Metricas | None = None,
        espera_entre_tentativas: float = 0.2,
        falhas_para_abrir: int = 5,
        aberto_por_segundos: float = 30.0,
    ) -> None:
        self.registro = registro  # trocado por inteiro na recarga (atribuição atômica)
        self.identidade = identidade
        self.idempotencia = idempotencia or Idempotencia()
        self.segredos = dict(segredos or {})
        self.metricas = metricas or Metricas()
        self._espera = espera_entre_tentativas
        self._disjuntor = (falhas_para_abrir, aberto_por_segundos)
        self._estados: dict[str, _EstadoDoDominio] = {}
        self._http = httpx.AsyncClient(transport=transporte, follow_redirects=False,
                                       headers={"user-agent": "agent-hub-tool-runtime"})

    async def fechar(self) -> None:
        await self._http.aclose()

    # --- entrada MCP --------------------------------------------------------------------

    async def chamar(
        self, servidor: str, nome: str, argumentos: Mapping[str, Any] | None, headers: Mapping[str, str]
    ) -> types.CallToolResult:
        """tools/call: nunca levanta; todo erro vira resultado com isError (4.4)."""
        inicio = time.perf_counter()
        compilada = self.registro.buscar(servidor, nome)
        dominio = compilada.dominio.nome if compilada else servidor
        campos: dict[str, Any] = {"dominio": dominio, "servidor": servidor, "tool": nome,
                                  "trace_id": headers.get("traceparent") or uuid.uuid4().hex}
        resultado: Resultado | None = None
        try:
            if compilada is None:
                raise FalhaDeTool(f"tool {nome!r} não existe neste servidor", "tool_desconhecida")
            resultado = await self.executar(compilada, dict(argumentos or {}), headers.get(HEADER))
            campos["status"] = "replay" if resultado.replay else "ok"
            texto = serializar(resultado.projecao.estruturado)
            return types.CallToolResult(content=[types.TextContent(text=texto)],
                                        structured_content=resultado.projecao.estruturado)
        except FalhaDeTool as falha:
            campos |= {"status": falha.status, "http_status": falha.http_status}
            return _erro(falha.mensagem)
        except ToolError as exc:  # lançado por um handler: mensagem escrita para o LLM
            campos["status"] = "erro_do_handler"
            return _erro(str(exc))
        except Exception:
            log.exception("erro interno executando %s/%s", servidor, nome)
            campos["status"] = "erro_interno"
            return _erro(f"erro interno do runtime ao executar {nome}; tente de novo")
        finally:
            latencia = (time.perf_counter() - inicio) * 1000
            projecao = resultado.projecao if resultado else None
            campos |= {
                "latencia_ms": round(latencia, 1),
                "bytes": projecao.bytes if projecao else 0,
                "truncado": bool(projecao and projecao.truncado),
                "omitidos": projecao.omitidos if projecao else 0,
            }
            if resultado:
                campos |= {"http_status": resultado.http_status, "tentativas": resultado.tentativas}
            self.metricas.registrar(dominio, nome, campos["status"], latencia, campos["bytes"], campos["truncado"])
            log_da_chamada(**campos)

    # --- semântica ----------------------------------------------------------------------

    async def executar(self, compilada: ToolCompilada, argumentos: dict[str, Any], token: str | None) -> Resultado:
        tool, dominio = compilada.tool, compilada.dominio
        args = validar(compilada.validador, tool.input, argumentos)  # 2
        claims = await self._identificar(dominio.nome, dominio.exige_identidade, token)  # 3
        estado = self._estado(compilada)
        if estado.limite is not None and not estado.limite.permitir():
            raise FalhaDeTool(f"limite de requisições do domínio {dominio.nome} atingido; tente de novo em instantes",
                              "limite_de_taxa")
        if tool.access != "write":
            return await self._uma_vez(compilada, args, claims, None)

        campo = tool.doc["idempotency"]["key_from"].removeprefix("input.")  # 4
        chave = str(args[campo])
        escopo = f"{dominio.nome}/{tool.nome}/{(claims or {}).get('sub') or '-'}"
        executado: dict[str, Resultado] = {}

        async def operacao() -> dict[str, Any]:
            executado["r"] = r = await self._uma_vez(compilada, args, claims, chave)
            return {"valor": r.projecao.valor, "estruturado": r.projecao.estruturado, "omitidos": r.projecao.omitidos}

        argumentos_da_impressao = {k: v for k, v in args.items() if k != campo}
        try:
            salvo, replay = await self.idempotencia.executar(escopo, chave, argumentos_da_impressao, operacao)
        except ConflitoDeIdempotencia:
            raise FalhaDeTool(f"{campo} já usada com outros argumentos; gere uma chave nova", "conflito_de_idempotencia") from None
        except EmAndamento:
            raise FalhaDeTool(f"chamada com este {campo} ainda em processamento; tente de novo em instantes",
                              "em_andamento") from None
        estruturado = {**salvo["estruturado"], "replay": replay}
        projecao = Projecao(valor=salvo["valor"], estruturado=estruturado, omitidos=salvo.get("omitidos", 0),
                            bytes=len(serializar(estruturado).encode()))
        original = executado.get("r")
        return Resultado(projecao, replay=replay, http_status=original.http_status if original else None,
                         tentativas=original.tentativas if original else 0)

    async def _identificar(self, dominio: str, exige: bool, token: str | None) -> dict[str, Any] | None:
        if not exige:
            return None
        if self.identidade is None:
            raise FalhaDeTool(f"o domínio {dominio} exige identidade, mas o runtime está sem IdP", "erro_de_configuracao")
        try:
            return await self.identidade.validar_claims(token)
        except IdentidadeInvalida as exc:
            log.info("token de cliente recusado (%s): %s", dominio, exc)  # motivo só no log
            raise FalhaDeTool(MENSAGEM_GENERICA, "nao_autenticado") from None

    async def _uma_vez(
        self, compilada: ToolCompilada, args: dict[str, Any], claims: dict[str, Any] | None, chave: str | None
    ) -> Resultado:
        tool, dominio = compilada.tool, compilada.dominio
        resposta_cfg = tool.doc.get("response") or {}
        max_bytes = (dominio.spec.get("defaults") or {}).get("max_response_bytes", MAX_BYTES_PADRAO)

        if compilada.handler is not None:
            saida = compilada.handler(args, self._contexto(compilada, claims))
            if inspect.isawaitable(saida):
                saida = await saida
            if not isinstance(saida, dict):
                raise FalhaDeTool(f"o handler de {tool.nome} devolveu {type(saida).__name__}, não um objeto", "erro_do_handler")
            projecao = projetar(saida, compilada.pick, resposta_cfg.get("max_items"), max_bytes, resposta_cfg.get("empty_message"))
            return Resultado(projecao)

        request = tool.request
        try:
            req = montar(request, compilada.base_url, dominio.base_url_env, args, claims, self.segredos)
        except ClaimAusente as exc:
            log.info("token de cliente sem o claim usado pela tool %s: %s", tool.nome, exc)
            raise FalhaDeTool(MENSAGEM_GENERICA, "nao_autenticado") from None
        cabecalho = (tool.doc.get("idempotency") or {}).get("forward_header")
        if chave is not None and cabecalho:
            req.headers[cabecalho.lower()] = chave
        retries = request.get("retries", 0) if tool.access == "read" else 0
        resposta, tentativas = await self._enviar(compilada, req, self._timeout_ms(compilada), retries)
        if not 200 <= resposta.status_code < 300:
            mensagem = mensagem_de_erro_http(tool.doc.get("errors") or {}, dominio.nome, resposta.status_code,
                                             resposta.content, resposta.headers.get("content-type", ""))
            raise FalhaDeTool(mensagem, "erro_da_api", resposta.status_code)
        corpo = _json(resposta, dominio.nome)
        projecao = projetar(corpo, compilada.pick, resposta_cfg.get("max_items"), max_bytes, resposta_cfg.get("empty_message"))
        return Resultado(projecao, http_status=resposta.status_code, tentativas=tentativas)

    # --- HTTP, timeout, retries e circuit breaker ----------------------------------------

    def _timeout_ms(self, compilada: ToolCompilada) -> int:
        padrao_do_dominio = (compilada.dominio.spec.get("defaults") or {}).get("timeout_ms", TIMEOUT_PADRAO_MS)
        return (compilada.tool.request or {}).get("timeout_ms", padrao_do_dominio)

    def _estado(self, compilada: ToolCompilada) -> _EstadoDoDominio:
        nome = compilada.dominio.nome
        rps = (compilada.dominio.spec.get("rateLimit") or {}).get("rps")
        estado = self._estados.get(nome)
        if estado is None:
            estado = self._estados[nome] = _EstadoDoDominio(None, Disjuntor(*self._disjuntor), None)
        if estado.rps != rps:  # rps mudou numa recarga: limite novo; o disjuntor continua
            estado.limite, estado.rps = (LimiteDeTaxa(rps) if rps else None), rps
        return estado

    async def _enviar(
        self, compilada: ToolCompilada, req: Requisicao, timeout_ms: int, retries: int
    ) -> tuple[httpx.Response, int]:
        dominio = compilada.dominio.nome
        disjuntor = self._estado(compilada).disjuntor
        if not disjuntor.permitir():
            raise FalhaDeTool(f"a API do domínio {dominio} está temporariamente indisponível (circuito aberto); "
                              "tente de novo em instantes", "circuito_aberto")
        resolvido = False
        try:
            for tentativa in range(retries + 1):
                ultima = tentativa == retries
                try:
                    resposta = await self._http.request(
                        req.metodo, req.url, params=req.params, headers=req.headers,
                        json=req.json if req.tem_corpo else None, timeout=timeout_ms / 1000,
                    )
                except httpx.TimeoutException:
                    if not ultima:
                        await asyncio.sleep(self._espera * 2**tentativa)
                        continue
                    disjuntor.falha()
                    resolvido = True
                    raise FalhaDeTool(f"a API do domínio {dominio} não respondeu em {timeout_ms} ms; tente de novo",
                                      "timeout") from None
                except httpx.HTTPError:
                    disjuntor.falha()
                    resolvido = True
                    raise FalhaDeTool(f"a API do domínio {dominio} está inacessível; tente mais tarde",
                                      "erro_de_conexao") from None
                if resposta.status_code >= 500 and not ultima:
                    await asyncio.sleep(self._espera * 2**tentativa)
                    continue
                disjuntor.falha() if resposta.status_code >= 500 else disjuntor.sucesso()
                resolvido = True
                return resposta, tentativa
            raise AssertionError("inalcançável")
        finally:
            if not resolvido:  # cancelado ou erro inesperado: não prende o teste do meio-aberto
                disjuntor.liberar()

    def _contexto(self, compilada: ToolCompilada, claims: dict[str, Any] | None) -> ContextoDoHandler:
        tool, dominio = compilada.tool, compilada.dominio
        errors = tool.doc.get("errors") or {}

        async def enviar(metodo: str, caminho: str, *, params=None, json=None, headers=None) -> Any:
            req = Requisicao(metodo=metodo, url=compilada.base_url.rstrip("/") + caminho,
                             params=[(k, _texto_de_query(v)) for k, v in (params or {}).items() if v is not None],
                             headers={"accept": "application/json", **{k.lower(): v for k, v in (headers or {}).items()}},
                             json=json, tem_corpo=json is not None)
            resposta, _ = await self._enviar(compilada, req, self._timeout_ms(compilada), 0)
            if not 200 <= resposta.status_code < 300:
                raise ToolError(mensagem_de_erro_http(errors, dominio.nome, resposta.status_code, resposta.content,
                                                      resposta.headers.get("content-type", "")))
            return _json(resposta, dominio.nome)

        return ContextoDoHandler(
            dominio=dominio.nome,
            tool=tool.nome,
            cliente=ClienteVerificado(claims) if claims is not None else None,
            http=HttpDoDominio(enviar),
            log=logging.getLogger(f"agent_hub.handlers.{dominio.nome}.{tool.nome}"),
            segredos=self.segredos,
        )


def _texto_de_query(valor: Any) -> str:
    return ("true" if valor else "false") if isinstance(valor, bool) else str(valor)


def _json(resposta: httpx.Response, dominio: str) -> Any:
    if len(resposta.content) > MAX_BYTES_DA_API:
        raise FalhaDeTool(f"a API do domínio {dominio} devolveu uma resposta grande demais", "resposta_grande_demais")
    if not resposta.content.strip():
        return None
    try:
        return json.loads(resposta.content)
    except ValueError:
        raise FalhaDeTool(f"a API do domínio {dominio} devolveu uma resposta que não é JSON", "resposta_invalida",
                          resposta.status_code) from None


def _erro(mensagem: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=mensagem)], is_error=True)

