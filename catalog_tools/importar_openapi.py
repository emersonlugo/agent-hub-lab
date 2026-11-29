"""Rascunho de manifesto a partir de uma operação OpenAPI (seção 8 da especificação).

A OpenAPI é matéria-prima, não definição: o rascunho sai com o schema completo
(`$ref` resolvido, `enum`, limites, `format`, `default`), mas com `description` vazia e
`examples` de esqueleto. Por isso **não passa no lint** até alguém curá-lo, de propósito.
Parâmetros de identidade (username, customer_id, cpf...) saem do input e viram
{token.sub}, marcados com `# REVISAR`.

Uso:
    ./hub import-openapi --domain loja --spec https://petstore3.swagger.io/api/v3/openapi.json \\
        --operation getUserByName [--name meu_cadastro] [--out arquivo.yaml] [--force]
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import httpx
import yaml

from catalog_tools.lint import e_nome_de_identidade
from catalog_tools.manifesto import API_VERSION

REVISAR = "# REVISAR"
METODOS = ("get", "post", "put", "patch", "delete")
# palavras-chave de OpenAPI 3.0 que não são JSON Schema 2020-12 (ou não servem ao LLM)
FORA_DO_JSON_SCHEMA = {"xml", "externalDocs", "discriminator", "example", "nullable", "deprecated"}


class ErroDeImportacao(Exception):
    pass


def carregar_spec(origem: str) -> dict:
    if origem.startswith(("http://", "https://")):
        resposta = httpx.get(origem, timeout=30, follow_redirects=True)
        resposta.raise_for_status()
        texto = resposta.text
    else:
        texto = Path(origem).read_text(encoding="utf-8")
    spec = yaml.safe_load(texto)  # YAML é superconjunto de JSON
    if not isinstance(spec, dict) or "paths" not in spec:
        raise ErroDeImportacao(f"{origem}: não parece uma spec OpenAPI (sem `paths`)")
    return spec


def snake_case(nome: str) -> str:
    nome = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", nome)
    return re.sub(r"[^a-z0-9]+", "_", nome.lower()).strip("_")


def _alvo(spec: dict, ref: str) -> Any:
    if not ref.startswith("#/"):
        raise ErroDeImportacao(f"$ref externo não suportado: {ref}")
    alvo: Any = spec
    for parte in ref[2:].split("/"):
        parte = parte.replace("~1", "/").replace("~0", "~")
        if not isinstance(alvo, dict) or parte not in alvo:
            raise ErroDeImportacao(f"$ref quebrado: {ref}")
        alvo = alvo[parte]
    return alvo


def resolver(spec: dict, no: Any, pilha: tuple[str, ...] = ()) -> Any:
    """Substitui todo `$ref` local pelo conteúdo, recursivamente. Ciclo vira objeto aberto."""
    if isinstance(no, list):
        return [resolver(spec, item, pilha) for item in no]
    if not isinstance(no, dict):
        return no
    if "$ref" in no:
        ref = no["$ref"]
        if ref in pilha:
            return {"type": "object", "description": f"REVISAR: referência circular a {ref.rsplit('/', 1)[-1]}"}
        irmaos = {k: v for k, v in no.items() if k != "$ref"}
        return {**resolver(spec, copy.deepcopy(_alvo(spec, ref)), (*pilha, ref)), **resolver(spec, irmaos, pilha)}
    return {k: resolver(spec, v, pilha) for k, v in no.items()}


def para_json_schema(schema: Any) -> Any:
    """Schema de OpenAPI 3.0 -> JSON Schema 2020-12: nullable vira tipo null, example vira examples."""
    if isinstance(schema, list):
        return [para_json_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    novo = {k: para_json_schema(v) for k, v in schema.items() if k not in FORA_DO_JSON_SCHEMA}
    if schema.get("nullable") and isinstance(novo.get("type"), str):
        novo["type"] = [novo["type"], "null"]
    if "example" in schema and "examples" not in schema:
        novo["examples"] = [schema["example"]]
    return novo


def _operacao(spec: dict, operation_id: str) -> tuple[str, str, dict, list]:
    for caminho, item in (spec.get("paths") or {}).items():
        item = resolver(spec, item)
        for metodo in METODOS:
            operacao = item.get(metodo)
            if isinstance(operacao, dict) and operacao.get("operationId") == operation_id:
                return metodo.upper(), caminho, operacao, item.get("parameters") or []
    disponiveis = sorted(
        o["operationId"] for i in (spec.get("paths") or {}).values() for m, o in i.items()
        if m in METODOS and isinstance(o, dict) and o.get("operationId")
    )
    raise ErroDeImportacao(f"operação {operation_id!r} não está na spec. Disponíveis: {', '.join(disponiveis)}")


def _ler_dominio(catalog: Path, nome: str) -> dict:
    arquivo = catalog / "domains" / nome / "domain.yaml"
    if not arquivo.is_file():
        raise ErroDeImportacao(f"domínio {nome!r} não existe em {catalog}/domains; crie o domain.yaml antes")
    return yaml.safe_load(arquivo.read_text(encoding="utf-8"))


def rascunho(spec: dict, operation_id: str, dominio: dict, nome: str | None = None) -> tuple[dict, set[str]]:
    """Devolve (manifesto, marcas): `marcas` são trechos do YAML que levam `# REVISAR`."""
    metodo, caminho, operacao, parametros_do_caminho = _operacao(spec, operation_id)
    base_env = dominio["spec"]["baseUrlEnv"]
    por_chave = {(p["name"], p["in"]): p for p in parametros_do_caminho}
    por_chave |= {(p["name"], p["in"]): p for p in operacao.get("parameters") or []}

    propriedades: dict[str, Any] = {}
    obrigatorios: list[str] = []
    query: dict[str, str] = {}
    headers: dict[str, str] = {}
    marcas: set[str] = set()
    url = caminho
    for (original, lugar), parametro in por_chave.items():
        if lugar == "cookie":
            continue
        if lugar == "header":  # header da API costuma ser credencial: vai para o cofre
            valor = "{secret." + re.sub(r"[^A-Z0-9]+", "_", original.upper()).strip("_") + "}"
            headers[original] = valor
            marcas.add(valor)
            continue
        if e_nome_de_identidade(original):
            marca = "{token.sub}"
            marcas.add(marca)
            if lugar == "path":
                url = url.replace("{" + original + "}", marca)
            else:
                query[original] = marca
            continue
        campo = snake_case(original)
        schema = para_json_schema(parametro.get("schema") or {"type": "string"})
        if parametro.get("description") and "description" not in schema:
            schema = {**schema, "description": " ".join(str(parametro["description"]).split())}
        propriedades[campo] = schema
        if parametro.get("required") or lugar == "path":
            obrigatorios.append(campo)
        if lugar == "path":
            url = url.replace("{" + original + "}", "{input." + campo + "}")
        else:
            query[original] = "{input." + campo + "}"

    body: dict[str, Any] | None = None
    conteudo = ((operacao.get("requestBody") or {}).get("content") or {})
    schema_do_corpo = (conteudo.get("application/json") or {}).get("schema")
    if schema_do_corpo is not None:
        schema_do_corpo = para_json_schema(schema_do_corpo)
        body = {}
        for original, sub in (schema_do_corpo.get("properties") or {}).items():
            if isinstance(sub, dict) and sub.get("readOnly"):
                continue
            if e_nome_de_identidade(original):
                body[original] = "{token.sub}"
                marcas.add("{token.sub}")
                continue
            campo = snake_case(original)
            if campo in propriedades:
                campo = f"corpo_{campo}"
            propriedades[campo] = sub
            body[original] = "{input." + campo + "}"
            if original in (schema_do_corpo.get("required") or []):
                obrigatorios.append(campo)

    escrita = metodo != "GET"
    if escrita:
        propriedades["idempotency_key"] = {
            "type": "string", "minLength": 8, "maxLength": 128,
            "description": "Chave única da intenção; reutilize-a ao repetir a mesma chamada.",
        }
        obrigatorios.append("idempotency_key")

    manifesto: dict[str, Any] = {
        "apiVersion": API_VERSION,
        "kind": "Tool",
        "name": nome or snake_case(operation_id),
        "description": "",
        "access": "write" if escrita else "read",
    }
    if escrita:
        manifesto["confirmation"] = "required"
    entrada: dict[str, Any] = {"type": "object"}
    if obrigatorios:
        entrada["required"] = list(dict.fromkeys(obrigatorios))
    entrada["properties"] = propriedades
    manifesto["input"] = entrada
    if escrita:
        manifesto["idempotency"] = {"key_from": "input.idempotency_key"}
    request: dict[str, Any] = {"method": metodo, "url": "{env." + base_env + "}" + url}
    if query:
        request["query"] = query
    if headers:
        request["headers"] = headers
    if body is not None:
        request["body"] = body
    manifesto["request"] = request
    erros = {
        codigo: " ".join(str(r.get("description", "")).split())
        for codigo, r in (operacao.get("responses") or {}).items()
        if re.fullmatch(r"[45][0-9]{2}|[45]XX", str(codigo)) and isinstance(r, dict) and r.get("description")
    }
    if erros:
        manifesto["errors"] = {k.lower(): v for k, v in erros.items()}
        marcas.add("errors:")
    exemplo: dict[str, Any] = {"name": "REVISAR", "input": {}, "expect": {"status": "ok"}}
    if dominio["spec"].get("identity") == "customer-token-required":
        exemplo = {"name": "REVISAR", "customer": "REVISAR", "input": {}, "expect": {"status": "ok"}}
    manifesto["examples"] = [exemplo]
    return manifesto, marcas


def renderizar(manifesto: dict, marcas: set[str], operation_id: str, origem: str, resumo: str) -> str:
    texto = yaml.safe_dump(manifesto, allow_unicode=True, sort_keys=False, width=1000)
    linhas = []
    for linha in texto.splitlines():
        if linha.startswith("description: ''"):
            linhas.append("# REVISAR: escreva para o LLM, com 60+ caracteres: quando usar a tool e o que ela retorna.")
            if resumo:
                linhas.append(f"# Na spec: {resumo}")
        if any(m in linha for m in marcas) and not linha.lstrip().startswith("#"):
            motivo = {
                "{token.sub}": "identidade: vem do token verificado, nunca do LLM (confira o claim)",
                "errors:": "mensagens da spec, em inglês: reescreva para o LLM",
            }
            explicacao = next((v for k, v in motivo.items() if k in linha), "segredo do runtime: confirme o nome no cofre")
            linha = f"{linha}  {REVISAR}: {explicacao}"
        linhas.append(linha)
    linhas.append("# REVISAR: projeção e limites da resposta (seção 4.3), por exemplo:")
    linhas.append("# response:")
    linhas.append('#   pick: "{campo: campoDaApi}"')
    linhas.append("#   max_items: 20")
    cabecalho = [
        f"# RASCUNHO gerado por `hub import-openapi` a partir de {operation_id} ({origem}).",
        "# Não passa no lint até ser curado: descrição, exemplos, response e cada # REVISAR.",
    ]
    return "\n".join(cabecalho + linhas) + "\n"


def importar(
    catalog: Path, dominio: str, origem: str, operation_id: str, *, nome: str | None = None,
    saida: Path | None = None, sobrescrever: bool = False,
) -> Path:
    doc_dominio = _ler_dominio(catalog, dominio)
    spec = carregar_spec(origem)
    manifesto, marcas = rascunho(spec, operation_id, doc_dominio, nome)
    _, _, operacao, _ = _operacao(spec, operation_id)
    resumo = " ".join(str(operacao.get("summary") or operacao.get("description") or "").split())
    destino = saida or catalog / "domains" / dominio / "tools" / f"{manifesto['name']}.yaml"
    if destino.exists() and not sobrescrever:
        raise ErroDeImportacao(f"{destino} já existe; use --force para sobrescrever")
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(renderizar(manifesto, marcas, operation_id, origem, resumo), encoding="utf-8")
    return destino
