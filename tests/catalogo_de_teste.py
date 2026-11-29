"""Catálogos mínimos em pasta temporária e uma API falsa, para testar lint e runtime offline."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import yaml

BASE_ENV = "API_BASE"
BASE_URL = "http://api.teste/v1"
AMBIENTE = {BASE_ENV: BASE_URL}
DESCRICAO = "Ferramenta de teste do runtime. Use quando o teste pedir; retorna o que a API falsa devolver."


def dominio(nome: str = "api", identity: str = "none", **spec: Any) -> dict:
    return {
        "apiVersion": "agenthub/v1",
        "kind": "Domain",
        "metadata": {"name": nome, "owner": "time-teste", "maintainer": "time-teste"},
        "spec": {
            "description": f"Domínio de teste {nome}",
            "baseUrlEnv": BASE_ENV,
            "identity": identity,
            "dataClassification": "publico",
            "slo": {"availability": "99.0", "p95LatencyMs": 500},
            **spec,
        },
    }


def tool_leitura(nome: str = "ler_coisa", **campos: Any) -> dict:
    doc = {
        "apiVersion": "agenthub/v1",
        "kind": "Tool",
        "name": nome,
        "description": DESCRICAO,
        "access": "read",
        "input": {"type": "object", "properties": {"q": {"type": "string"}}},
        "request": {"method": "GET", "url": "{env.API_BASE}/coisas", "query": {"q": "{input.q}"}},
        "examples": [{"name": "padrão", "input": {}, "expect": {"status": "ok"}}],
    }
    return _mesclar(doc, campos)


def tool_escrita(nome: str = "criar_coisa", **campos: Any) -> dict:
    doc = {
        "apiVersion": "agenthub/v1",
        "kind": "Tool",
        "name": nome,
        "description": DESCRICAO,
        "access": "write",
        "confirmation": "required",
        "input": {
            "type": "object",
            "required": ["valor", "idempotency_key"],
            "properties": {"valor": {"type": "integer"}, "idempotency_key": {"type": "string", "minLength": 8}},
        },
        "idempotency": {"key_from": "input.idempotency_key"},
        "request": {"method": "POST", "url": "{env.API_BASE}/coisas", "body": {"valor": "{input.valor}"}},
        "examples": [{"name": "padrão", "input": {"valor": 1, "idempotency_key": "exemplo-01"}, "expect": {"status": "ok"}}],
    }
    return _mesclar(doc, campos)


def _mesclar(doc: dict, campos: dict) -> dict:
    """Campos com valor None são removidos do manifesto."""
    doc = copy.deepcopy(doc)
    for chave, valor in campos.items():
        if valor is None:
            doc.pop(chave, None)
        else:
            doc[chave] = valor
    return doc


def escrever(
    pasta: Path,
    tools: list[dict],
    *,
    doc_dominio: dict | None = None,
    handlers: str | None = None,
    consumidores: list[dict] | None = None,
) -> Path:
    """Escreve catalog/ com um domínio. Devolve a pasta do catálogo."""
    doc_dominio = doc_dominio or dominio()
    nome = doc_dominio["metadata"]["name"]
    raiz = pasta / "catalog"
    (raiz / "domains" / nome / "tools").mkdir(parents=True, exist_ok=True)
    (raiz / "consumers").mkdir(parents=True, exist_ok=True)
    (raiz / "domains" / nome / "domain.yaml").write_text(yaml.safe_dump(doc_dominio, allow_unicode=True), encoding="utf-8")
    for tool in tools:
        if tool.get("examples") and doc_dominio["spec"]["identity"] != "none":
            for exemplo in tool["examples"]:
                exemplo.setdefault("customer", "ana")
        arquivo = raiz / "domains" / nome / "tools" / f"{tool['name']}.yaml"
        arquivo.write_text(yaml.safe_dump(tool, allow_unicode=True, sort_keys=False), encoding="utf-8")
    if handlers is not None:
        (raiz / "domains" / nome / "handlers.py").write_text(handlers, encoding="utf-8")
    for consumidor in consumidores or []:
        arquivo = raiz / "consumers" / f"{consumidor['metadata']['name']}.yaml"
        arquivo.write_text(yaml.safe_dump(consumidor, allow_unicode=True), encoding="utf-8")
    return raiz


Resposta = httpx.Response | Callable[[httpx.Request], httpx.Response]


class ApiFalsa:
    """Responde por "MÉTODO /caminho" (sem a base); guarda cada requisição recebida."""

    def __init__(self, rotas: dict[str, Resposta | list[Resposta]] | None = None) -> None:
        self.rotas = rotas or {}
        self.requisicoes: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requisicoes.append(request)
        chave = f"{request.method} {request.url.path.removeprefix('/v1')}"
        resposta = self.rotas.get(chave, httpx.Response(200, json={"ok": True}))
        if isinstance(resposta, list):
            resposta = resposta.pop(0) if len(resposta) > 1 else resposta[0]
        return resposta(request) if callable(resposta) else resposta

    @property
    def ultima(self) -> httpx.Request:
        return self.requisicoes[-1]

    def corpo(self, i: int = -1) -> Any:
        return json.loads(self.requisicoes[i].content)

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)
