"""Manifestos do catálogo (docs/TOOL_MANIFEST_SPEC.md): schema, modelo e placeholders.

Um só carregador para o lint, o gerador de config do gateway, o Tool Runtime e o
importador de OpenAPI. Este módulo só descreve e lê; quem decide se o catálogo é
válido é `catalog_tools.lint`.

Estrutura:
    catalog/domains/<dominio>/domain.yaml      kind: Domain
    catalog/domains/<dominio>/tools/<tool>.yaml kind: Tool
    catalog/domains/<dominio>/handlers.py       opcional (tools em código)
    catalog/consumers/<consumidor>.yaml        kind: Consumer
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

API_VERSION = "agenthub/v1"
# O nome do domínio vira nome de servidor no gateway e prefixo das tools
# ("catalogo-listar_pets..."); o LiteLLM recusa o separador "-" (SEP-986).
NOME_DE_DOMINIO = r"^[a-z][a-z0-9_]{1,40}$"
NOME_DE_TOOL = r"^[a-z][a-z0-9_]{2,63}$"
# Escritas ficam num servidor próprio no gateway e num endpoint próprio no runtime
# (privilégio mínimo, docs/FINDINGS.md seção 8.3; "Decisões" da especificação).
SUFIXO_ESCRITA = "_escrita"
METODOS_DE_LEITURA = ("GET",)
METODOS_DE_ESCRITA = ("POST", "PUT", "PATCH", "DELETE")
ORIGENS = ("input", "token", "env", "secret")
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
PLACEHOLDER_VALIDO = re.compile(r"^(input|token|env|secret)\.([A-Za-z_][A-Za-z0-9_]*)$")

_ESCALAR = {"type": ["string", "number", "integer", "boolean", "null"]}

SCHEMA_DE_TOOL: dict[str, Any] = {
    "type": "object",
    "required": ["apiVersion", "kind", "name", "description", "access", "input"],
    "additionalProperties": False,
    "properties": {
        "apiVersion": {"const": API_VERSION},
        "kind": {"const": "Tool"},
        "name": {"type": "string", "pattern": NOME_DE_TOOL},
        "description": {"type": "string"},
        "access": {"enum": ["read", "write"]},
        "input": {
            "type": "object",
            "required": ["type"],
            "properties": {
                "type": {"const": "object"},
                "properties": {"type": "object"},
                # aplicado sempre pelo runtime; o manifesto não pode abrir mão
                "additionalProperties": {"const": False},
            },
        },
        "request": {
            "type": "object",
            "required": ["method", "url"],
            "additionalProperties": False,
            "properties": {
                "method": {"enum": [*METODOS_DE_LEITURA, *METODOS_DE_ESCRITA]},
                "url": {"type": "string", "minLength": 1},
                "query": {"type": "object", "additionalProperties": _ESCALAR},
                "headers": {"type": "object", "additionalProperties": {"type": "string"}},
                "body": {"type": "object"},
                "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 60000},
                "retries": {"type": "integer", "minimum": 0, "maximum": 3},
            },
        },
        "handler": {"type": "string", "pattern": r"^python:[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)+$"},
        "response": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "pick": {"type": "string", "minLength": 1},
                "max_items": {"type": "integer", "minimum": 1},
                "empty_message": {"type": "string", "minLength": 1},
            },
        },
        "errors": {
            "type": "object",
            "propertyNames": {"pattern": r"^([1-5][0-9]{2}|[45]xx)$"},
            "additionalProperties": {"type": "string", "minLength": 1},
        },
        "confirmation": {"const": "required"},
        "idempotency": {
            "type": "object",
            "required": ["key_from"],
            "additionalProperties": False,
            "properties": {
                "key_from": {"type": "string", "pattern": r"^input\.[A-Za-z_][A-Za-z0-9_]*$"},
                "forward_header": {"type": "string", "pattern": r"^[A-Za-z0-9-]+$"},
            },
        },
        "examples": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "input", "expect"],
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string", "minLength": 1},
                    "customer": {"type": "string", "minLength": 1},
                    "input": {"type": "object"},
                    "expect": {
                        "type": "object",
                        "required": ["status"],
                        "additionalProperties": False,
                        "properties": {"status": {"enum": ["ok", "error"]}, "shape": {"type": "object"}},
                    },
                },
            },
        },
    },
}

SCHEMA_DE_DOMINIO: dict[str, Any] = {
    "type": "object",
    "required": ["apiVersion", "kind", "metadata", "spec"],
    "additionalProperties": False,
    "properties": {
        "apiVersion": {"const": API_VERSION},
        "kind": {"const": "Domain"},
        "metadata": {
            "type": "object",
            "required": ["name", "owner", "maintainer"],
            "additionalProperties": False,
            "properties": {
                "name": {"type": "string", "pattern": NOME_DE_DOMINIO},
                "owner": {"type": "string", "minLength": 1},
                "maintainer": {"type": "string", "minLength": 1},
            },
        },
        "spec": {
            "type": "object",
            "required": ["description", "baseUrlEnv", "identity", "dataClassification", "slo"],
            "additionalProperties": False,
            "properties": {
                "description": {"type": "string", "minLength": 1},
                "baseUrlEnv": {"type": "string", "pattern": r"^[A-Z][A-Z0-9_]*$"},
                "identity": {"enum": ["none", "customer-token-required"]},
                "defaults": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 60000},
                        "max_response_bytes": {"type": "integer", "minimum": 256},
                    },
                },
                "rateLimit": {
                    "type": "object",
                    "required": ["rps"],
                    "additionalProperties": False,
                    "properties": {"rps": {"type": "number", "exclusiveMinimum": 0}},
                },
                "dataClassification": {"type": "string", "minLength": 1},
                "slo": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "availability": {"type": "string"},
                        "p95LatencyMs": {"type": "integer", "minimum": 1},
                    },
                },
            },
        },
    },
}

SCHEMA_DE_CONSUMIDOR: dict[str, Any] = {
    "type": "object",
    "required": ["apiVersion", "kind", "metadata", "spec"],
    "additionalProperties": False,
    "properties": {
        "apiVersion": {"const": API_VERSION},
        "kind": {"const": "Consumer"},
        "metadata": {
            "type": "object",
            "required": ["name", "owner"],
            "properties": {"name": {"type": "string", "pattern": r"^[a-z][a-z0-9-]{1,40}$"}, "owner": {"type": "string"}},
        },
        "spec": {
            "type": "object",
            "required": ["domains"],
            "properties": {
                "description": {"type": "string"},
                "domains": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["name", "access", "approvedBy"],
                        "additionalProperties": False,
                        "properties": {
                            "name": {"type": "string"},
                            "access": {"enum": ["read", "write"]},
                            "approvedBy": {"type": "string", "minLength": 1},
                        },
                    },
                },
            },
        },
    },
}


@dataclass(frozen=True)
class Placeholder:
    bruto: str  # o texto entre chaves, como escrito
    origem: str | None  # input | token | env | secret; None se o formato não for reconhecido
    nome: str | None


def placeholders(texto: Any) -> list[Placeholder]:
    if not isinstance(texto, str):
        return []
    achados = []
    for bruto in PLACEHOLDER.findall(texto):
        valido = PLACEHOLDER_VALIDO.match(bruto)
        achados.append(Placeholder(bruto, *(valido.groups() if valido else (None, None))))
    return achados


def placeholder_inteiro(texto: Any) -> Placeholder | None:
    """O placeholder que ocupa o valor inteiro ("{input.x}"), ou None."""
    if isinstance(texto, str) and texto.startswith("{") and texto.endswith("}") and texto.count("{") == 1:
        achados = placeholders(texto)
        return achados[0] if achados and achados[0].origem else None
    return None


def textos_da_requisicao(request: dict) -> list[tuple[str, str]]:
    """Cada texto da `request` que pode ter placeholder, com o lugar: url, query, headers, body."""
    textos: list[tuple[str, str]] = [("url", request.get("url", ""))]
    textos += [("query", v) for v in (request.get("query") or {}).values() if isinstance(v, str)]
    textos += [("headers", v) for v in (request.get("headers") or {}).values() if isinstance(v, str)]

    def corpo(valor: Any) -> None:
        if isinstance(valor, str):
            textos.append(("body", valor))
        elif isinstance(valor, dict):
            for v in valor.values():
                corpo(v)
        elif isinstance(valor, list):
            for v in valor:
                corpo(v)

    corpo(request.get("body"))
    return textos


@dataclass
class Tool:
    dominio: str
    arquivo: Path
    doc: dict = field(repr=False)

    @property
    def nome(self) -> str:
        return self.doc["name"]

    @property
    def access(self) -> str:
        return self.doc["access"]

    @property
    def descricao(self) -> str:
        return " ".join(str(self.doc.get("description", "")).split())

    @property
    def input(self) -> dict:
        return self.doc["input"]

    @property
    def request(self) -> dict | None:
        return self.doc.get("request")

    @property
    def handler(self) -> str | None:
        return self.doc.get("handler")

    @property
    def servidor(self) -> str:
        """Servidor do gateway (e endpoint do runtime) onde a tool aparece."""
        return self.dominio + (SUFIXO_ESCRITA if self.access == "write" else "")

    def usa_token(self) -> bool:
        return any(p.origem == "token" for _, t in textos_da_requisicao(self.request or {}) for p in placeholders(t))


@dataclass
class Dominio:
    nome: str
    pasta: Path
    doc: dict = field(repr=False)
    tools: dict[str, Tool] = field(default_factory=dict)

    @property
    def spec(self) -> dict:
        return self.doc["spec"]

    @property
    def base_url_env(self) -> str:
        return self.spec["baseUrlEnv"]

    @property
    def exige_identidade(self) -> bool:
        return self.spec["identity"] == "customer-token-required"

    def tools_de(self, access: str) -> list[str]:
        return sorted(n for n, t in self.tools.items() if t.access == access)

    def servidores(self) -> dict[str, str]:
        """Servidores deste domínio no gateway: nome -> read|write (só os que têm tools)."""
        nomes = {"read": self.nome, "write": self.nome + SUFIXO_ESCRITA}
        return {nomes[a]: a for a in ("read", "write") if self.tools_de(a)}


@dataclass
class Consumidor:
    nome: str
    arquivo: Path
    dominios: dict[str, str]  # domínio -> read|write


@dataclass
class Catalogo:
    pasta: Path
    dominios: dict[str, Dominio] = field(default_factory=dict)
    consumidores: list[Consumidor] = field(default_factory=list)

    def servidores(self) -> dict[str, tuple[Dominio, str]]:
        return {s: (d, a) for d in self.dominios.values() for s, a in d.servidores().items()}
