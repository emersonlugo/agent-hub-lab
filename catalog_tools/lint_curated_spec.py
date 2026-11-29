"""Lint da spec OpenAPI curada (gate de CI do nível 0).

No nível 0 o gateway transforma cada operação da spec em tool, então a spec é o
contrato com o agente. O lint garante que ela é só-leitura, que os nomes das
tools são intenções em snake_case, que as descrições servem a um LLM e que
nenhum parâmetro identifica pessoa ou conta.

Uso: python -m catalog_tools.lint_curated_spec caminho/da/spec.yaml [...]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

METODOS_HTTP = {"get", "put", "post", "delete", "patch", "options", "head", "trace"}
DESCRICAO_MINIMA = 60
# snake_case com pelo menos duas palavras: "listar_pets", não "pets" nem "getPetById"
OPERATION_ID_VALIDO = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")
TERMOS_DE_IDENTIDADE = {
    "user", "username", "customer", "client", "cliente", "account", "conta",
    "cpf", "cnpj", "document", "documento", "email", "phone", "telefone", "merchant",
}
URL = re.compile(r"https?://\S+")


def _palavras(nome: str) -> list[str]:
    """Quebra camelCase, snake_case, kebab-case e {path} em palavras minúsculas."""
    nome = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", nome)
    return [p.lower() for p in re.split(r"[^A-Za-z0-9]+", nome) if p]


def _e_identidade(nome: str) -> bool:
    palavras = _palavras(nome)
    if "userid" in palavras or "user_id" in nome.lower():
        return True
    return any(p in TERMOS_DE_IDENTIDADE or p.rstrip("s") in TERMOS_DE_IDENTIDADE for p in palavras)


def _resolver(spec: dict, item: dict) -> dict:
    ref = item.get("$ref") if isinstance(item, dict) else None
    if not ref or not ref.startswith("#/"):
        return item
    alvo: object = spec
    for parte in ref[2:].split("/"):
        alvo = alvo.get(parte, {}) if isinstance(alvo, dict) else {}
    return alvo if isinstance(alvo, dict) else {}


def lint_spec(spec: dict) -> list[str]:
    """Devolve a lista de erros encontrados; lista vazia significa spec aprovada."""
    erros: list[str] = []
    info = spec.get("info") or {}
    if not URL.search(str(info.get("description", ""))):
        erros.append("info.description precisa citar a URL da spec original (origem)")

    paths = spec.get("paths") or {}
    if not paths:
        erros.append("spec sem operações em 'paths'")

    vistos: dict[str, str] = {}
    for caminho, item in paths.items():
        if _e_identidade(caminho):
            erros.append(f"{caminho}: caminho identifica pessoa ou conta")
        params_do_caminho = item.get("parameters", []) if isinstance(item, dict) else []
        for metodo, operacao in (item or {}).items():
            if metodo not in METODOS_HTTP:
                continue
            onde = f"{metodo.upper()} {caminho}"
            if metodo != "get":
                erros.append(f"{onde}: só GET é permitido no nível 0")
            if "requestBody" in operacao:
                erros.append(f"{onde}: requestBody não é permitido no nível 0")

            op_id = operacao.get("operationId")
            if not op_id or not OPERATION_ID_VALIDO.match(op_id):
                erros.append(f"{onde}: operationId inválido {op_id!r} (use snake_case com intenção, ex.: listar_pets)")
            elif op_id in vistos:
                erros.append(f"{onde}: operationId {op_id!r} duplicado (já usado em {vistos[op_id]})")
            else:
                vistos[op_id] = onde

            # O LiteLLM (v1.110.4) usa `summary` como descrição da tool quando ele existe,
            # ignorando `description`. Proibimos `summary` para o texto validado ser o que o LLM lê.
            if "summary" in operacao:
                erros.append(f"{onde}: remova `summary` (o gateway o usaria no lugar de description)")
            descricao = " ".join(str(operacao.get("description", "")).split())
            if len(descricao) < DESCRICAO_MINIMA:
                erros.append(
                    f"{onde}: description com {len(descricao)} caracteres; mínimo {DESCRICAO_MINIMA} "
                    "(diga ao LLM quando usar e o que retorna)"
                )

            for param in [*params_do_caminho, *operacao.get("parameters", [])]:
                nome = _resolver(spec, param).get("name", "")
                if _e_identidade(nome):
                    erros.append(f"{onde}: parâmetro {nome!r} identifica pessoa ou conta")
    return erros


def lint_file(caminho: str | Path) -> list[str]:
    try:
        spec = yaml.safe_load(Path(caminho).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [f"não consegui ler a spec: {exc}"]
    if not isinstance(spec, dict):
        return ["a spec não é um objeto YAML/JSON"]
    return lint_spec(spec)


def main(argv: list[str]) -> int:
    if not argv:
        print("uso: python -m catalog_tools.lint_curated_spec <spec> [...]", file=sys.stderr)
        return 2
    falhou = False
    for caminho in argv:
        erros = lint_file(caminho)
        if erros:
            falhou = True
            print(f"REPROVADA: {caminho}")
            for erro in erros:
                print(f"  - {erro}")
        else:
            print(f"aprovada: {caminho}")
    return 1 if falhou else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
