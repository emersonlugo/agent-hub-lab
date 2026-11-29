"""Lint do catálogo: as 12 regras da seção 6 de docs/TOOL_MANIFEST_SPEC.md.

Cada problema diz o arquivo, a regra e como corrigir. O gerador de config e o Tool
Runtime (na partida e em cada recarga) só aceitam um catálogo sem problemas.

Uso: python -m catalog_tools.lint [--catalog catalog]   (sai com 1 se houver problema)
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jmespath
import yaml
from jmespath.exceptions import JMESPathError
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from catalog_tools.manifesto import (
    METODOS_DE_ESCRITA,
    SCHEMA_DE_CONSUMIDOR,
    SCHEMA_DE_DOMINIO,
    SCHEMA_DE_TOOL,
    Catalogo,
    Consumidor,
    Dominio,
    Tool,
    placeholders,
    textos_da_requisicao,
)

REGRAS = {
    1: "schema",
    2: "leitura-segura",
    3: "escrita-protegida",
    4: "identidade-no-input",
    5: "token-sem-identidade",
    6: "url-do-dominio",
    7: "segredo-fora-de-headers",
    8: "input-inexistente",
    9: "descricao-curta",
    10: "sem-exemplos",
    11: "request-ou-handler",
    12: "pick-invalido",
}
DESCRICAO_MINIMA = 60
TERMOS_DE_IDENTIDADE = {
    "user", "username", "user_id", "customer", "customer_id", "client", "cliente",
    "account", "conta", "cpf", "cnpj", "document", "email", "phone", "merchant",
}
# "qualquer combinação de caixa ou separador": UserId, user-id e USER_ID viram "userid"
_IDENTIDADE_NORMALIZADA = {re.sub(r"[^a-z0-9]", "", t) for t in TERMOS_DE_IDENTIDADE}


@dataclass(frozen=True)
class Problema:
    arquivo: Path
    regra: int
    mensagem: str
    correcao: str

    def __str__(self) -> str:
        return f"{_relativo(self.arquivo)}: [regra {self.regra} · {REGRAS[self.regra]}] {self.mensagem}. Como corrigir: {self.correcao}"


def _relativo(arquivo: Path) -> str:
    try:
        return str(arquivo.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(arquivo)


def e_nome_de_identidade(nome: str) -> bool:
    return re.sub(r"[^a-z0-9]", "", nome.lower()) in _IDENTIDADE_NORMALIZADA


def _erros_de_schema(doc: Any, schema: dict) -> list[str]:
    erros = sorted(Draft202012Validator(schema).iter_errors(doc), key=lambda e: list(e.absolute_path))
    return [f"{'.'.join(map(str, e.absolute_path)) or '(raiz)'}: {e.message}" for e in erros[:5]]


def _ler_yaml(arquivo: Path, problemas: list[Problema]) -> Any:
    try:
        return yaml.safe_load(arquivo.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        problemas.append(Problema(arquivo, 1, f"YAML inválido ({exc})", "corrija a sintaxe do YAML"))
        return None


def _propriedades(schema: Any, caminho: str = "") -> list[tuple[str, str]]:
    """(caminho, nome) de toda propriedade do schema, inclusive aninhada em objetos e listas."""
    if not isinstance(schema, dict):
        return []
    achadas = []
    for nome, sub in (schema.get("properties") or {}).items():
        achadas.append((f"{caminho}{nome}", nome))
        achadas += _propriedades(sub, f"{caminho}{nome}.")
    for chave in ("items", "additionalProperties"):
        achadas += _propriedades(schema.get(chave), f"{caminho}[]." if chave == "items" else caminho)
    for chave in ("anyOf", "oneOf", "allOf"):
        for sub in schema.get(chave) or []:
            achadas += _propriedades(sub, caminho)
    return achadas


def _funcoes_do_modulo(arquivo: Path) -> set[str] | None:
    try:
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    return {n.name for n in arvore.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}


def arquivo_do_handler(pasta_dominios: Path, handler: str) -> tuple[Path, str]:
    """`python:loja.handlers.resumo` -> (catalog/domains/loja/handlers.py, "resumo")."""
    *modulo, funcao = handler.removeprefix("python:").split(".")
    return pasta_dominios.joinpath(*modulo).with_suffix(".py"), funcao


def lint_tool(tool: Tool, dominio: Dominio, problemas: list[Problema]) -> None:
    doc, arq = tool.doc, tool.arquivo
    erro = lambda regra, msg, correcao: problemas.append(Problema(arq, regra, msg, correcao))  # noqa: E731

    # 1. schema da especificação (e o `input` tem de ser um JSON Schema válido)
    for detalhe in _erros_de_schema(doc, SCHEMA_DE_TOOL):
        erro(1, f"fora do schema do manifesto ({detalhe})", "siga a tabela 4.1 da especificação")
    try:
        Draft202012Validator.check_schema(doc.get("input") or {})
    except SchemaError as exc:
        erro(1, f"`input` não é um JSON Schema 2020-12 válido ({exc.message})", "corrija o schema do input")
    if doc.get("name") and arq.stem != doc["name"]:
        erro(1, f"o arquivo deveria se chamar {doc['name']}.yaml", "um arquivo por tool, com o nome da tool")

    access, request = doc.get("access"), doc.get("request")
    request = request if isinstance(request, dict) else None
    metodo = (request or {}).get("method")

    # 2. leitura é GET, sem confirmação nem idempotência
    if access == "read":
        if request and metodo != "GET":
            erro(2, f"tool de leitura usa {metodo}", "leitura só com GET; para escrever, use access: write")
        for campo in ("confirmation", "idempotency"):
            if campo in doc:
                erro(2, f"tool de leitura declara `{campo}`", f"remova `{campo}` (só vale para access: write)")
        if request and "body" in request:
            erro(2, "tool de leitura com `body`", "remova o body; leitura passa argumentos no path ou na query")
    if access == "write" and request and metodo not in METODOS_DE_ESCRITA:
        erro(2, f"tool de escrita usa {metodo}", f"escrita usa {', '.join(METODOS_DE_ESCRITA)}")

    # 3. escrita exige confirmação e idempotência (e nunca repete)
    propriedades = (doc.get("input") or {}).get("properties") or {}
    if access == "write":
        if doc.get("confirmation") != "required":
            erro(3, "tool de escrita sem `confirmation: required`", "adicione `confirmation: required`")
        idem = doc.get("idempotency")
        if not isinstance(idem, dict):
            erro(3, "tool de escrita sem `idempotency`", "adicione `idempotency: {key_from: input.idempotency_key}`")
        else:
            campo = str(idem.get("key_from", "")).removeprefix("input.")
            schema = propriedades.get(campo) or {}
            if schema.get("type") != "string" or int(schema.get("minLength") or 0) < 8:
                erro(3, f"`idempotency.key_from` aponta para `{campo}`, que não é string com minLength >= 8 no input",
                     f"declare `{campo}: {{type: string, minLength: 8}}` no input")
            elif campo not in ((doc.get("input") or {}).get("required") or []):
                erro(3, f"`{campo}` (chave de idempotência) não é obrigatório", f"inclua `{campo}` em input.required")
        if request and request.get("retries"):
            erro(3, "tool de escrita com `retries`", "remova `retries`: escrita nunca repete")

    # 4. nada de identidade como argumento: ela vem do token
    for caminho, nome in _propriedades(doc.get("input")):
        if e_nome_de_identidade(nome):
            erro(4, f"o input tem a propriedade de identidade `{caminho}`",
                 "remova-a e use {token.sub} (ou outro claim, {token.<claim>}) na request")

    textos = textos_da_requisicao(request or {})
    achados = [(lugar, p) for lugar, texto in textos for p in placeholders(texto)]
    for lugar, p in achados:
        if p.origem is None:
            erro(1, f"placeholder desconhecido {{{p.bruto}}} em {lugar}",
                 "use {input.<campo>}, {token.<claim>}, {env.<VAR>} ou {secret.<NOME>}")
        elif p.origem in ("input", "token") and lugar not in ("url", "query", "body"):
            erro(1, f"{{{p.bruto}}} em {lugar}", "{input.*} e {token.*} só aparecem no path, na query ou no body")

    # 5. {token.*} só em domínio com identidade
    if not dominio.exige_identidade:
        for lugar, p in achados:
            if p.origem == "token":
                erro(5, f"usa {{{p.bruto}}}, mas o domínio {dominio.nome} tem identity: none",
                     "tire o placeholder ou mude o domínio para identity: customer-token-required")

    # 6. a URL começa na base do próprio domínio, e {env.*} não aparece em outro lugar
    if request:
        url, base = str(request.get("url", "")), f"{{env.{dominio.base_url_env}}}"
        resto = url.removeprefix(base)
        if not url.startswith(base) or (resto and not resto.startswith("/")):
            erro(6, f"a url {url!r} não começa com {base}/", f"escreva a url como \"{base}/<caminho>\"")
        for lugar, p in achados:
            if p.origem == "env" and not (lugar == "url" and url.startswith(f"{{{p.bruto}}}") and p.nome == dominio.base_url_env):
                erro(6, f"{{{p.bruto}}} em {lugar}", f"{{env.*}} só no início da url, e só {base}")

    # 7. segredo só em headers
    for lugar, p in achados:
        if p.origem == "secret" and lugar != "headers":
            erro(7, f"{{{p.bruto}}} em {lugar}", "segredos só em `headers` (nunca em url, query ou body)")

    # 8. todo {input.x} existe no input
    for lugar, p in achados:
        if p.origem == "input" and p.nome not in propriedades:
            erro(8, f"{{input.{p.nome}}} em {lugar}, mas `{p.nome}` não está em input.properties",
                 f"declare `{p.nome}` no input ou corrija o nome")

    # 9. descrição para o LLM
    descricao = " ".join(str(doc.get("description") or "").split())
    if len(descricao) < DESCRICAO_MINIMA:
        erro(9, f"descrição com {len(descricao)} caracteres (mínimo {DESCRICAO_MINIMA})",
             "escreva para o LLM: quando usar a tool e o que ela retorna")

    # 10. ao menos um exemplo, coerente com o input
    exemplos = doc.get("examples")
    if not exemplos:
        erro(10, "nenhum `examples`", "adicione ao menos um exemplo (name, input, expect) para o teste de contrato")
    elif isinstance(exemplos, list):
        try:
            validador = Draft202012Validator({**(doc.get("input") or {}), "additionalProperties": False})
        except SchemaError:
            validador = None
        for exemplo in exemplos:
            if not isinstance(exemplo, dict):
                continue
            nome = exemplo.get("name", "?")
            if validador and isinstance(exemplo.get("input"), dict):
                for falha in list(validador.iter_errors(exemplo["input"]))[:1]:
                    erro(10, f"o exemplo {nome!r} não passa no input ({falha.message})", "corrija o input do exemplo")
            if dominio.exige_identidade and not exemplo.get("customer"):
                erro(10, f"o exemplo {nome!r} não diz o `customer`", "o domínio exige identidade: informe o cliente do teste")
            shape = (exemplo.get("expect") or {}).get("shape")
            if isinstance(shape, dict):
                try:
                    Draft202012Validator.check_schema(shape)
                except SchemaError as exc:
                    erro(10, f"`expect.shape` do exemplo {nome!r} é inválido ({exc.message})", "corrija o JSON Schema")

    # 11. exatamente um: request ou handler (e o handler existe)
    if ("request" in doc) == ("handler" in doc):
        erro(11, "precisa de `request` ou de `handler`, e só de um deles",
             "chamada HTTP única: `request`; lógica (composição, regra): `handler`")
    elif isinstance(doc.get("handler"), str) and doc["handler"].startswith("python:"):
        modulo = doc["handler"].removeprefix("python:").split(".")
        arquivo, funcao = arquivo_do_handler(dominio.pasta.parent, doc["handler"])
        if modulo[0] != dominio.nome:
            erro(11, f"o handler {doc['handler']!r} está fora do domínio {dominio.nome}",
                 f"use python:{dominio.nome}.<modulo>.<funcao>")
        elif funcao not in (_funcoes_do_modulo(arquivo) or set()):
            erro(11, f"o handler {doc['handler']!r} não existe ({_relativo(arquivo)} sem `def {funcao}`)",
                 "crie a função ou corrija o caminho")

    # 12. pick compila como JMESPath
    pick = (doc.get("response") or {}).get("pick") if isinstance(doc.get("response"), dict) else None
    if isinstance(pick, str):
        try:
            jmespath.compile(pick)
        except JMESPathError as exc:
            erro(12, f"o `pick` não compila como JMESPath ({str(exc).splitlines()[0]})", "corrija a expressão")


def carregar_e_validar(pasta: Path) -> tuple[Catalogo, list[Problema]]:
    """Lê o catálogo inteiro e aplica as regras. Tools ou domínios inválidos ficam de fora do Catalogo."""
    problemas: list[Problema] = []
    catalogo = Catalogo(pasta=pasta)
    pasta_dominios = pasta / "domains"
    for pasta_dominio in sorted(p for p in pasta_dominios.glob("*") if p.is_dir() and not p.name.startswith(("_", "."))):
        arquivo = pasta_dominio / "domain.yaml"
        if not arquivo.is_file():
            problemas.append(Problema(pasta_dominio, 1, "pasta de domínio sem domain.yaml", "crie o domain.yaml (seção 3)"))
            continue
        doc = _ler_yaml(arquivo, problemas)
        if doc is None:
            continue
        detalhes = _erros_de_schema(doc, SCHEMA_DE_DOMINIO)
        for detalhe in detalhes:
            problemas.append(Problema(arquivo, 1, f"fora do schema do domínio ({detalhe})", "siga a seção 3 da especificação"))
        if detalhes:
            continue
        if doc["metadata"]["name"] != pasta_dominio.name:
            problemas.append(Problema(arquivo, 1, f"metadata.name {doc['metadata']['name']!r} ≠ pasta {pasta_dominio.name!r}",
                                      "use o nome da pasta"))
            continue
        dominio = Dominio(nome=pasta_dominio.name, pasta=pasta_dominio, doc=doc)
        for arquivo_tool in sorted((pasta_dominio / "tools").glob("*.yaml")):
            doc_tool = _ler_yaml(arquivo_tool, problemas)
            if doc_tool is None:
                continue
            if not isinstance(doc_tool, dict):
                problemas.append(Problema(arquivo_tool, 1, "o manifesto não é um objeto YAML", "siga a seção 4"))
                continue
            tool = Tool(dominio=dominio.nome, arquivo=arquivo_tool, doc=doc_tool)
            antes = len(problemas)
            lint_tool(tool, dominio, problemas)
            if len(problemas) == antes:
                if tool.nome in dominio.tools:
                    problemas.append(Problema(arquivo_tool, 1, f"tool {tool.nome!r} repetida no domínio", "nomes únicos"))
                else:
                    dominio.tools[tool.nome] = tool
        if not dominio.tools and not any(p.arquivo.is_relative_to(pasta_dominio) for p in problemas):
            problemas.append(Problema(arquivo, 1, "domínio sem nenhuma tool", "adicione tools/<tool>.yaml"))
        catalogo.dominios[dominio.nome] = dominio

    for nome in sorted(catalogo.dominios):
        escrita = catalogo.dominios[nome].servidores()
        for servidor in escrita:
            if servidor != nome and servidor in catalogo.dominios:
                problemas.append(Problema(catalogo.dominios[nome].pasta / "domain.yaml", 1,
                                          f"o servidor de escrita {servidor!r} colide com o domínio de mesmo nome",
                                          "renomeie um dos domínios"))

    for arquivo in sorted((pasta / "consumers").glob("*.yaml")):
        doc = _ler_yaml(arquivo, problemas)
        if doc is None:
            continue
        detalhes = _erros_de_schema(doc, SCHEMA_DE_CONSUMIDOR)
        for detalhe in detalhes:
            problemas.append(Problema(arquivo, 1, f"fora do schema do consumidor ({detalhe})", "siga a seção 2"))
        if detalhes:
            continue
        acessos: dict[str, str] = {}
        for pedido in doc["spec"]["domains"]:
            if pedido["name"] not in catalogo.dominios:
                problemas.append(Problema(arquivo, 1, f"domínio inexistente {pedido['name']!r}", "use um domínio de catalog/domains"))
            elif pedido["name"] in acessos:
                problemas.append(Problema(arquivo, 1, f"domínio {pedido['name']!r} repetido", "um pedido por domínio"))
            else:
                acessos[pedido["name"]] = pedido["access"]
        catalogo.consumidores.append(Consumidor(nome=doc["metadata"]["name"], arquivo=arquivo, dominios=acessos))
    if not catalogo.dominios:
        problemas.append(Problema(pasta_dominios, 1, "nenhum domínio no catálogo", "crie catalog/domains/<dominio>/"))
    return catalogo, problemas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--catalog", default="catalog", type=Path)
    args = parser.parse_args(argv)
    catalogo, problemas = carregar_e_validar(args.catalog)
    for problema in problemas:
        print(f"ERRO {problema}", file=sys.stderr)
    if problemas:
        print(f"lint: {len(problemas)} problema(s)", file=sys.stderr)
        return 1
    total = sum(len(d.tools) for d in catalogo.dominios.values())
    print(f"lint OK: {len(catalogo.dominios)} domínio(s), {total} tool(s), {len(catalogo.consumidores)} consumidor(es)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
