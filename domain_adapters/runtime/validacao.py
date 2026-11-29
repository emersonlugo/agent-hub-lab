"""Passo 2 da semântica: argumentos contra o `input` (JSON Schema 2020-12), com erro legível."""

from __future__ import annotations

import copy
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from domain_adapters.runtime.erros import FalhaDeTool

TIPOS = {
    "integer": "inteiro", "number": "número", "string": "texto", "boolean": "booleano",
    "array": "lista", "object": "objeto", "null": "nulo",
}
MAXIMO_DE_MENSAGENS = 3


def schema_exposto(input_schema: dict) -> dict:
    """O schema que o runtime aplica e publica no tools/list: `additionalProperties: false` sempre."""
    schema = copy.deepcopy(input_schema)
    schema.setdefault("properties", {})
    schema["additionalProperties"] = False
    return schema


def criar_validador(input_schema: dict) -> Draft202012Validator:
    # format_checker: `format` (date, email, uuid...) também é validado, não só anotado
    return Draft202012Validator(schema_exposto(input_schema), format_checker=Draft202012Validator.FORMAT_CHECKER)


def aplicar_defaults(input_schema: dict, argumentos: dict[str, Any]) -> dict[str, Any]:
    """Preenche os `default` de primeiro nível que o chamador não mandou ("Decisões", D4)."""
    completos = dict(argumentos)
    for nome, sub in (input_schema.get("properties") or {}).items():
        if nome not in completos and isinstance(sub, dict) and "default" in sub:
            completos[nome] = copy.deepcopy(sub["default"])
    return completos


def _valor(v: Any) -> str:
    return "null" if v is None else str(v).lower() if isinstance(v, bool) else str(v)


def mensagem(erro: ValidationError) -> str:
    caminho = ".".join(str(p) for p in erro.absolute_path)
    campo = f"`{caminho}`" if caminho else "os argumentos"
    v, vv = erro.validator, erro.validator_value
    if v == "required":
        faltando = [c for c in vv if isinstance(erro.instance, dict) and c not in erro.instance]
        prefixo = f"{caminho}." if caminho else ""
        return "; ".join(f"`{prefixo}{c}` é obrigatório" for c in faltando) or erro.message
    if v == "additionalProperties":
        conhecidos = set((erro.schema.get("properties") or {}) if isinstance(erro.schema, dict) else ())
        extras = sorted(set(erro.instance) - conhecidos) if isinstance(erro.instance, dict) else []
        onde = f" em `{caminho}`" if caminho else ""
        return f"argumento desconhecido{onde}: " + ", ".join(f"`{e}`" for e in extras)
    textos = {
        "enum": lambda: f"{campo} deve ser um de: {', '.join(_valor(x) for x in vv)}",
        "const": lambda: f"{campo} deve ser {_valor(vv)}",
        "type": lambda: f"{campo} deve ser do tipo {' ou '.join(TIPOS.get(t, t) for t in ([vv] if isinstance(vv, str) else vv))}",
        "minimum": lambda: f"{campo} deve ser maior ou igual a {vv}",
        "maximum": lambda: f"{campo} deve ser menor ou igual a {vv}",
        "exclusiveMinimum": lambda: f"{campo} deve ser maior que {vv}",
        "exclusiveMaximum": lambda: f"{campo} deve ser menor que {vv}",
        "multipleOf": lambda: f"{campo} deve ser múltiplo de {vv}",
        "minLength": lambda: f"{campo} deve ter ao menos {vv} caracteres",
        "maxLength": lambda: f"{campo} deve ter no máximo {vv} caracteres",
        "pattern": lambda: f"{campo} deve seguir o padrão {vv}",
        "format": lambda: f"{campo} deve estar no formato {vv}",
        "minItems": lambda: f"{campo} deve ter ao menos {vv} itens",
        "maxItems": lambda: f"{campo} deve ter no máximo {vv} itens",
        "uniqueItems": lambda: f"{campo} não pode ter itens repetidos",
    }
    return textos[v]() if v in textos else f"{campo}: {erro.message}"


def validar(validador: Draft202012Validator, input_schema: dict, argumentos: Any) -> dict[str, Any]:
    """Devolve os argumentos com os defaults, ou levanta FalhaDeTool com até 3 mensagens legíveis."""
    if not isinstance(argumentos, dict):
        raise FalhaDeTool("argumentos inválidos: esperado um objeto", "entrada_invalida")
    completos = aplicar_defaults(input_schema, argumentos)
    erros = sorted(validador.iter_errors(completos), key=lambda e: (list(map(str, e.absolute_path)), e.validator))
    if erros:
        mensagens = list(dict.fromkeys(mensagem(e) for e in erros))
        raise FalhaDeTool("argumentos inválidos: " + "; ".join(mensagens[:MAXIMO_DE_MENSAGENS]), "entrada_invalida")
    return completos
