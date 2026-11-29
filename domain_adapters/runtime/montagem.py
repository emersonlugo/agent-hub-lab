"""Passo 5 (montagem): a `request` do manifesto vira uma requisição HTTP (seção 4.2).

Substituição simples, sem expressões:
- no path, o valor é URL-encoded e não pode conter `/`, `.`, `\\` nem caractere de controle;
  um {input.x} sem valor no path é erro de validação;
- na query, {input.x} sem valor omite o parâmetro; 0 e false SÃO enviados;
- no body, um placeholder que ocupa o valor inteiro preserva o tipo; dentro de texto, vira string;
- {secret.*} só em headers; {env.<baseUrlEnv>} só no início da url (o lint garante).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from catalog_tools.manifesto import PLACEHOLDER, Placeholder, placeholder_inteiro, placeholders
from domain_adapters.runtime.erros import FalhaDeTool

_AUSENTE = object()
_PROIBIDO_NO_PATH = re.compile(r"[/.\\\x00-\x1f\x7f]")


class ClaimAusente(Exception):
    """O manifesto usa {token.<claim>} e o token verificado não tem esse claim."""


@dataclass
class Requisicao:
    metodo: str
    url: str
    params: list[tuple[str, str]] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    json: Any = None
    tem_corpo: bool = False


def _texto(valor: Any) -> str:
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if valor is None:
        return ""
    if isinstance(valor, int | float | str):
        return str(valor)
    return json.dumps(valor, ensure_ascii=False, separators=(",", ":"))


class _Fontes:
    def __init__(self, argumentos: Mapping[str, Any], claims: Mapping[str, Any] | None, segredos: Mapping[str, str]):
        self.argumentos, self.claims, self.segredos = argumentos, claims or {}, segredos

    def valor(self, p: Placeholder) -> Any:
        if p.origem == "input":
            return self.argumentos.get(p.nome, _AUSENTE)
        if p.origem == "token":
            valor = self.claims.get(p.nome)
            if valor is None or valor == "":
                raise ClaimAusente(p.nome)
            return valor
        if p.origem == "secret":
            if p.nome not in self.segredos:
                raise FalhaDeTool(f"o runtime não tem o segredo {p.nome}; avise o time do domínio", "erro_de_configuracao")
            return self.segredos[p.nome]
        raise FalhaDeTool(f"placeholder {{{p.bruto}}} fora do lugar", "erro_de_configuracao")

    def interpolar(self, texto: str) -> Any:
        """Texto com placeholders -> string; _AUSENTE se algum {input.x} não veio."""
        ausente = False

        def trocar(m: re.Match) -> str:
            nonlocal ausente
            valor = self.valor(placeholders("{" + m.group(1) + "}")[0])
            if valor is _AUSENTE or valor is None:
                ausente = True
                return ""
            return _texto(valor)

        resultado = PLACEHOLDER.sub(trocar, texto)
        return _AUSENTE if ausente else resultado

    def resolver(self, valor: Any) -> Any:
        """Valor da query ou do body: placeholder inteiro preserva o tipo; texto interpola."""
        if isinstance(valor, str):
            inteiro = placeholder_inteiro(valor)
            if inteiro is not None:
                resolvido = self.valor(inteiro)
                return _AUSENTE if resolvido is None else resolvido
            return self.interpolar(valor) if placeholders(valor) else valor
        if isinstance(valor, dict):
            return {k: r for k, v in valor.items() if (r := self.resolver(v)) is not _AUSENTE}
        if isinstance(valor, list):
            return [r for v in valor if (r := self.resolver(v)) is not _AUSENTE]
        return valor


def _segmento(p: Placeholder, valor: Any) -> str:
    rotulo = f"`{p.nome}`" if p.origem == "input" else f"o claim {p.nome} do token"
    if valor is _AUSENTE or valor is None:
        raise FalhaDeTool(f"argumentos inválidos: `{p.nome}` é obrigatório", "entrada_invalida")
    if isinstance(valor, dict | list):
        raise FalhaDeTool(f"argumentos inválidos: {rotulo} não pode ser objeto ou lista", "entrada_invalida")
    texto = _texto(valor)
    if not texto or _PROIBIDO_NO_PATH.search(texto):
        if p.origem == "token":
            raise ClaimAusente(p.nome)  # claim com valor estranho: trata como identidade inválida
        raise FalhaDeTool(f"argumentos inválidos: {rotulo} não pode ser vazio nem conter '/', '.' ou '\\'", "entrada_invalida")
    return quote(texto, safe="")


def montar(
    request: Mapping[str, Any],
    base_url: str,
    base_url_env: str,
    argumentos: Mapping[str, Any],
    claims: Mapping[str, Any] | None = None,
    segredos: Mapping[str, str] | None = None,
) -> Requisicao:
    fontes = _Fontes(argumentos, claims, segredos or {})
    resto = request["url"].removeprefix(f"{{env.{base_url_env}}}")
    caminho = PLACEHOLDER.sub(lambda m: _segmento(p := placeholders("{" + m.group(1) + "}")[0], fontes.valor(p)), resto)
    req = Requisicao(metodo=request["method"], url=base_url.rstrip("/") + caminho)

    for nome, bruto in (request.get("query") or {}).items():
        valor = fontes.resolver(bruto)
        if valor is _AUSENTE or valor is None:
            continue
        for item in valor if isinstance(valor, list) else [valor]:
            req.params.append((nome, _texto(item)))

    req.headers["accept"] = "application/json"
    for nome, bruto in (request.get("headers") or {}).items():
        valor = fontes.interpolar(bruto) if placeholders(bruto) else bruto
        if valor is not _AUSENTE:
            req.headers[nome.lower()] = valor

    if "body" in request:
        req.json, req.tem_corpo = fontes.resolver(request["body"]), True
    return req
