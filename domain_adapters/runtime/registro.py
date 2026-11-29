"""Registro de tools: o catálogo validado e compilado, pronto para executar.

O registro é imutável. A recarga constrói um registro novo do zero (lint, schemas,
JMESPath, handlers, variáveis de ambiente) e só então troca a referência no runtime:
uma chamada em curso termina com o registro com que começou, e um catálogo inválido
nunca entra.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mcp_types as types
from jsonschema import Draft202012Validator
from jmespath.parser import ParsedResult

from catalog_tools.lint import arquivo_do_handler, carregar_e_validar
from catalog_tools.manifesto import Dominio, Tool
from domain_adapters.runtime.resposta import compilar_pick
from domain_adapters.runtime.validacao import criar_validador, schema_exposto


class CatalogoRecusado(Exception):
    def __init__(self, problemas: list[str]):
        self.problemas = problemas
        super().__init__("catálogo recusado:\n" + "\n".join(f"  - {p}" for p in problemas))


@dataclass(frozen=True)
class ToolCompilada:
    tool: Tool
    dominio: Dominio
    definicao: types.Tool
    validador: Draft202012Validator
    pick: ParsedResult | None
    handler: Callable[..., Any] | None
    base_url: str


@dataclass(frozen=True)
class Registro:
    versao: str
    tools: Mapping[tuple[str, str], ToolCompilada]  # (servidor, tool)
    dominios: Mapping[str, Dominio]

    @property
    def servidores(self) -> set[str]:
        return {s for s, _ in self.tools}

    def listar(self, servidor: str) -> list[types.Tool]:
        return [c.definicao for (s, _), c in sorted(self.tools.items()) if s == servidor]

    def buscar(self, servidor: str, nome: str) -> ToolCompilada | None:
        return self.tools.get((servidor, nome))


def anotacoes(tool: Tool) -> types.ToolAnnotations:
    """`access` vira ToolAnnotations. Escrita é idempotente porque o runtime exige idempotência."""
    if tool.access == "read":
        return types.ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
    destrutiva = (tool.request or {}).get("method") == "DELETE"
    return types.ToolAnnotations(read_only_hint=False, destructive_hint=destrutiva, idempotent_hint=True, open_world_hint=False)


def versao_do_catalogo(pasta: Path) -> str:
    resumo = hashlib.sha256()
    for arquivo in sorted((pasta / "domains").rglob("*")):
        if arquivo.is_file() and arquivo.suffix in (".yaml", ".py") and "__pycache__" not in arquivo.parts:
            resumo.update(str(arquivo.relative_to(pasta)).encode() + b"\0" + arquivo.read_bytes() + b"\0")
    return resumo.hexdigest()[:16]


# Módulos de handler já importados, por (arquivo, hash do conteúdo): um handler que não
# mudou mantém o módulo (e o estado dele) entre recargas; um que mudou é importado de novo.
_MODULOS: dict[tuple[Path, str], Any] = {}


def _importar_handler(pasta_dominios: Path, referencia: str) -> Callable[..., Any]:
    arquivo, funcao = arquivo_do_handler(pasta_dominios, referencia)
    conteudo = arquivo.read_bytes()
    digital = hashlib.sha256(conteudo).hexdigest()[:12]
    chave = (arquivo.resolve(), digital)
    if chave not in _MODULOS:
        relativo = arquivo.relative_to(pasta_dominios).with_suffix("")
        nome = "agenthub_handlers." + ".".join(relativo.parts) + f"_{digital}"
        spec = importlib.util.spec_from_file_location(nome, arquivo)
        modulo = importlib.util.module_from_spec(spec)
        sys.modules[nome] = modulo
        try:
            spec.loader.exec_module(modulo)
        except BaseException:
            sys.modules.pop(nome, None)
            raise
        _MODULOS[chave] = modulo
    alvo = getattr(_MODULOS[chave], funcao, None)
    if not callable(alvo):
        raise TypeError(f"{referencia}: `{funcao}` não é uma função")
    parametros = list(inspect.signature(alvo).parameters)
    if len(parametros) != 2:
        raise TypeError(f"{referencia}: o handler recebe (input, ctx), mas declara {parametros}")
    return alvo


def construir_registro(pasta: Path, ambiente: Mapping[str, str]) -> Registro:
    """Lint + compilação. Levanta CatalogoRecusado com todos os problemas encontrados."""
    versao = versao_do_catalogo(pasta)
    catalogo, problemas_de_lint = carregar_e_validar(pasta)
    problemas = [str(p) for p in problemas_de_lint]
    tools: dict[tuple[str, str], ToolCompilada] = {}
    for dominio in catalogo.dominios.values():
        base_url = ambiente.get(dominio.base_url_env, "")
        if not base_url.startswith(("http://", "https://")):
            problemas.append(f"domínio {dominio.nome}: a variável {dominio.base_url_env} (baseUrlEnv) não está definida no runtime")
            continue
        for tool in dominio.tools.values():
            try:
                handler = _importar_handler(pasta / "domains", tool.handler) if tool.handler else None
            except Exception as exc:  # erro no código do handler: o catálogo não entra
                problemas.append(f"{tool.arquivo}: handler {tool.handler} não carregou ({type(exc).__name__}: {exc})")
                continue
            definicao = types.Tool(
                name=tool.nome,
                description=tool.descricao,
                input_schema=schema_exposto(tool.input),
                annotations=anotacoes(tool),
            )
            tools[(tool.servidor, tool.nome)] = ToolCompilada(
                tool=tool,
                dominio=dominio,
                definicao=definicao,
                validador=criar_validador(tool.input),
                pick=compilar_pick((tool.doc.get("response") or {}).get("pick")),
                handler=handler,
                base_url=base_url,
            )
    if problemas:
        raise CatalogoRecusado(problemas)
    return Registro(versao=versao, tools=tools, dominios=dict(catalogo.dominios))
