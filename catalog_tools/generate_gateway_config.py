"""Compila os manifestos do catálogo para a config do gateway (LiteLLM).

Entrada: catalog/domains/*.yaml (kind McpServer) e catalog/consumers/*.yaml (kind Consumer).
Saída:   gateway/config.yaml   -> lido pelo LiteLLM (ninguém edita à mão)
         gateway/keys.plan.yaml -> permissões por consumidor, usado por scripts/bootstrap_keys.py
         gateway/politica_de_tools.yaml -> leitura|escrita por tool prefixada, usado pelos agentes

Privilégio mínimo em camadas:
- cada domínio vira até dois servidores no gateway: <dominio> (só leitura) e
  <dominio>_escrita (só escrita, apontando para spec.writeEndpoint);
- access groups são capacidades (leitura_<dominio>, escrita_<dominio>), não consumidores:
  uma key com só o grupo de leitura nunca enxerga uma tool de escrita;
- mcp_tool_permissions continua restringindo tool a tool, por cima dos grupos.

Uso: python -m catalog_tools.generate_gateway_config [--catalog catalog] [--out gateway] [--check]
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from catalog_tools.lint_curated_spec import lint_file

API_VERSION = "agenthub.stone/v1"
# Nome do servidor vira prefixo das tools ("catalogo-listar_pets..."); o LiteLLM recusa
# nomes com o separador "-" (SEP-986), então só minúsculas, dígitos e "_".
NOME_DE_SERVIDOR = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
NOME_DE_TOOL = re.compile(r"^[a-z][a-z0-9_]*$")
HEADER_DE_IDENTIDADE = "x-customer-token"
SUFIXO_ESCRITA = "_escrita"
# separador padrão do LiteLLM entre servidor e tool (MCP_TOOL_PREFIX_SEPARATOR)
SEPARADOR_DE_PREFIXO = "-"
ROTULO = {"read": "leitura", "write": "escrita"}
CABECALHO = (
    "# ARQUIVO GERADO por catalog_tools/generate_gateway_config.py — NÃO EDITE.\n"
    "# Fonte da verdade: catalog/. Para mudar, edite os manifestos e rode `make generate`.\n"
)


class CatalogoInvalido(Exception):
    def __init__(self, erros: list[str]):
        self.erros = erros
        super().__init__("catálogo inválido:\n" + "\n".join(f"  - {e}" for e in erros))


@dataclass
class Dominio:
    nome: str
    nivel: int
    descricao: str
    tools: dict[str, str]  # nome -> read|write
    manifesto: dict = field(repr=False)

    def tools_de(self, acesso: str) -> list[str]:
        return sorted(t for t, tipo in self.tools.items() if tipo == acesso)

    def servidores(self) -> dict[str, str]:
        """Servidores do gateway deste domínio: nome -> read|write (só os que têm tools)."""
        nomes = {"read": self.nome, "write": self.nome + SUFIXO_ESCRITA}
        return {nomes[a]: a for a in ("read", "write") if self.tools_de(a)}


@dataclass
class Consumidor:
    nome: str
    dominios: dict[str, str]  # nome do domínio -> read|write


def _ler_manifestos(pasta: Path, kind: str, erros: list[str]) -> list[tuple[Path, dict]]:
    lidos = []
    for arquivo in sorted(pasta.glob("*.yaml")):
        try:
            doc = yaml.safe_load(arquivo.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            erros.append(f"{arquivo.name}: YAML inválido ({exc})")
            continue
        if not isinstance(doc, dict) or doc.get("apiVersion") != API_VERSION or doc.get("kind") != kind:
            erros.append(f"{arquivo.name}: esperado apiVersion {API_VERSION} e kind {kind}")
            continue
        lidos.append((arquivo, doc))
    return lidos


def _carregar_dominio(arquivo: Path, doc: dict, catalog: Path, erros: list[str]) -> Dominio | None:
    meta, spec = doc.get("metadata") or {}, doc.get("spec") or {}
    nome = meta.get("name", "")
    onde = f"{arquivo.name} ({nome or 'sem nome'})"
    antes = len(erros)

    if not NOME_DE_SERVIDOR.match(nome):
        erros.append(f"{onde}: metadata.name deve casar com {NOME_DE_SERVIDOR.pattern}")
    for campo in ("owner", "maintainer"):
        if not meta.get(campo):
            erros.append(f"{onde}: metadata.{campo} é obrigatório")
    for campo in ("description", "dataClassification", "slo"):
        if not spec.get(campo):
            erros.append(f"{onde}: spec.{campo} é obrigatório")
    auth = spec.get("auth") or {}
    if not auth.get("type"):
        erros.append(f"{onde}: spec.auth.type é obrigatório")

    tools: dict[str, str] = {}
    nivel = spec.get("level")
    if nivel == 0:
        upstream = spec.get("upstream") or {}
        if not upstream.get("baseUrl"):
            erros.append(f"{onde}: spec.upstream.baseUrl é obrigatório no nível 0")
        if spec.get("identity") != "none":
            erros.append(f"{onde}: nível 0 exige identity: none (dado com dono vai para o nível 1)")
        caminho_spec = catalog / str(upstream.get("openapi", ""))
        if not upstream.get("openapi") or not caminho_spec.is_file():
            erros.append(f"{onde}: spec.upstream.openapi não encontrada em catalog/")
        else:
            erros_lint = lint_file(caminho_spec)
            erros.extend(f"{onde}: spec curada reprovada no lint: {e}" for e in erros_lint)
            if not erros_lint:
                spec_api = yaml.safe_load(caminho_spec.read_text(encoding="utf-8"))
                for item in spec_api["paths"].values():
                    for operacao in item.values():
                        if isinstance(operacao, dict) and "operationId" in operacao:
                            tools[operacao["operationId"]] = "read"
    elif nivel == 1:
        if not str(spec.get("endpoint", "")).startswith(("http://", "https://")):
            erros.append(f"{onde}: spec.endpoint (URL do adaptador) é obrigatório no nível 1")
        if spec.get("identity") != "customer-token-required":
            erros.append(f"{onde}: nível 1 exige identity: customer-token-required")
        if auth.get("type") != "bearer_token" or not auth.get("secretEnv"):
            erros.append(f"{onde}: nível 1 exige auth: {{type: bearer_token, secretEnv: <VAR>}}")
        for tool in spec.get("tools") or []:
            if not NOME_DE_TOOL.match(str(tool.get("name", ""))) or tool.get("access") not in ("read", "write"):
                erros.append(f"{onde}: tool inválida {tool!r} (precisa de name snake_case e access read|write)")
            else:
                tools[tool["name"]] = tool["access"]
        if not tools:
            erros.append(f"{onde}: nível 1 precisa listar spec.tools")
        escrita = spec.get("writeEndpoint")
        if "write" in tools.values():
            if not str(escrita or "").startswith(("http://", "https://")) or escrita == spec.get("endpoint"):
                erros.append(f"{onde}: tools de escrita exigem spec.writeEndpoint próprio (≠ spec.endpoint)")
            if not NOME_DE_SERVIDOR.match(nome + SUFIXO_ESCRITA):
                erros.append(f"{onde}: nome longo demais para o servidor {nome + SUFIXO_ESCRITA!r}")
        elif escrita:
            erros.append(f"{onde}: spec.writeEndpoint sem nenhuma tool de escrita")
    else:
        erros.append(f"{onde}: spec.level deve ser 0 ou 1")

    if len(erros) > antes:
        return None
    return Dominio(nome=nome, nivel=nivel, descricao=spec["description"], tools=tools, manifesto=doc)


def _carregar_consumidor(arquivo: Path, doc: dict, dominios: dict[str, Dominio], erros: list[str]):
    nome = (doc.get("metadata") or {}).get("name", "")
    onde = f"{arquivo.name} ({nome or 'sem nome'})"
    antes = len(erros)
    if not re.match(r"^[a-z][a-z0-9-]{1,40}$", nome):
        erros.append(f"{onde}: metadata.name inválido")
    acessos: dict[str, str] = {}
    pedidos = (doc.get("spec") or {}).get("domains") or []
    if not pedidos:
        erros.append(f"{onde}: spec.domains está vazio")
    for pedido in pedidos:
        dominio = pedido.get("name")
        if dominio not in dominios:
            erros.append(f"{onde}: domínio inexistente {dominio!r}")
        elif not pedido.get("approvedBy"):
            erros.append(f"{onde}: acesso a {dominio!r} sem approvedBy")
        elif pedido.get("access") not in ("read", "write"):
            erros.append(f"{onde}: access de {dominio!r} deve ser read|write")
        elif dominio in acessos:
            erros.append(f"{onde}: domínio {dominio!r} repetido")
        else:
            acessos[dominio] = pedido["access"]
    if len(erros) > antes:
        return None
    return Consumidor(nome=nome, dominios=acessos)


def grupo_de_acesso(dominio: str, acesso: str) -> str:
    # Grupo = capacidade, não consumidor: incluir um consumidor não muda a config do gateway.
    # O nome também aparece em URL (/<grupo>/mcp), então nada de "-"; e o prefixo evita
    # colidir com o nome de um servidor (loja_escrita é servidor, escrita_loja é grupo).
    return f"{ROTULO[acesso]}_{dominio}"


def compilar(catalog: Path, catalog_no_container: str = "/catalog") -> tuple[dict, dict, dict]:
    """Valida o catálogo e devolve (config do gateway, plano de keys, política de tools).

    Levanta CatalogoInvalido."""
    erros: list[str] = []
    dominios: dict[str, Dominio] = {}
    for arquivo, doc in _ler_manifestos(catalog / "domains", "McpServer", erros):
        dominio = _carregar_dominio(arquivo, doc, catalog, erros)
        if dominio is None:
            continue
        if dominio.nome in dominios:
            erros.append(f"{arquivo.name}: domínio {dominio.nome!r} declarado duas vezes")
        dominios[dominio.nome] = dominio
    consumidores: list[Consumidor] = []
    for arquivo, doc in _ler_manifestos(catalog / "consumers", "Consumer", erros):
        consumidor = _carregar_consumidor(arquivo, doc, dominios, erros)
        if consumidor is not None:
            consumidores.append(consumidor)
    if not dominios:
        erros.append("nenhum domínio válido em catalog/domains")
    derivados = {s for d in dominios.values() for s in d.servidores() if s != d.nome}
    for colisao in sorted(derivados & set(dominios)):
        erros.append(f"servidor {colisao!r} gerado por um domínio colide com outro domínio")
    if erros:
        raise CatalogoInvalido(erros)

    servidores: dict[str, dict] = {}
    politica: dict[str, str] = {}
    for dominio in dominios.values():
        spec = dominio.manifesto["spec"]
        for nome_servidor, acesso in dominio.servidores().items():
            descricao = f"Escritas do domínio {dominio.nome}. " * (acesso == "write") + dominio.descricao
            servidor: dict = {"description": descricao}
            if dominio.nivel == 0:
                servidor |= {
                    "url": spec["upstream"]["baseUrl"],
                    "spec_path": f"{catalog_no_container}/{spec['upstream']['openapi']}",
                    "auth_type": spec["auth"]["type"],
                }
            else:
                servidor |= {
                    "url": spec["endpoint"] if acesso == "read" else spec["writeEndpoint"],
                    "transport": "http",
                    "auth_type": "bearer_token",
                    "auth_value": f"os.environ/{spec['auth']['secretEnv']}",
                    # header de identidade do cliente, repassado do agente ao adaptador
                    "extra_headers": [HEADER_DE_IDENTIDADE],
                }
            servidor |= {
                "allowed_tools": dominio.tools_de(acesso),
                "access_groups": [grupo_de_acesso(dominio.nome, acesso)],
                "allow_all_keys": False,
            }
            servidores[nome_servidor] = servidor
            for tool in dominio.tools_de(acesso):
                politica[f"{nome_servidor}{SEPARADOR_DE_PREFIXO}{tool}"] = ROTULO[acesso]

    config = {
        "general_settings": {
            "master_key": "os.environ/LITELLM_MASTER_KEY",
            "database_url": "os.environ/DATABASE_URL",
            # key sem permissão de MCP explícita não enxerga nenhum servidor
            "require_key_mcp_access_defined": True,
        },
        "mcp_servers": servidores,
    }

    plano: dict = {"consumidores": {}}
    for consumidor in sorted(consumidores, key=lambda c: c.nome):
        # access: read -> só o servidor de leitura; access: write -> leitura e escrita
        grupos: list[str] = []
        tools_por_servidor: dict[str, list[str]] = {}
        for nome, concedido in sorted(consumidor.dominios.items()):
            for nome_servidor, acesso in dominios[nome].servidores().items():
                if acesso == "read" or concedido == "write":
                    grupos.append(grupo_de_acesso(nome, acesso))
                    tools_por_servidor[nome_servidor] = dominios[nome].tools_de(acesso)
        # Formato confirmado no spike (docs/FINDINGS.md, itens 3 e 8), enviado como está para
        # /key/generate: os grupos dão os servidores; mcp_tool_permissions, com nomes de tool
        # SEM prefixo, restringe as tools dentro deles (defesa em profundidade).
        plano["consumidores"][consumidor.nome] = {
            "key_alias": consumidor.nome,
            "servidores": sorted(tools_por_servidor),
            # Rota com os servidores na URL: mesmas tools, prefixos e permissões que /mcp/, mas
            # ~50 ms mais rápida por chamada no LiteLLM v1.110.4 (docs/FINDINGS.md, seção 10).
            "caminho_mcp": "/" + ",".join(sorted(tools_por_servidor)) + "/mcp",
            "object_permission": {
                "mcp_access_groups": sorted(grupos),
                "mcp_tool_permissions": dict(sorted(tools_por_servidor.items())),
            },
        }
    politica_de_tools = {"separador": SEPARADOR_DE_PREFIXO, "tools": dict(sorted(politica.items()))}
    return config, plano, politica_de_tools


CABECALHO_POLITICA = (
    "# Classificação de cada tool exposta pelo hub, pelo nome prefixado que o agente vê.\n"
    "# Serve para tools sem anotação MCP (o nível 0 do LiteLLM não gera readOnlyHint):\n"
    "# leitura roda direto; escrita, ou tool fora desta lista, pede confirmação.\n"
)


def renderizar(config: dict, plano: dict, politica: dict) -> dict[str, str]:
    dump = lambda d: yaml.safe_dump(d, sort_keys=False, allow_unicode=True, width=100)  # noqa: E731
    return {
        "config.yaml": CABECALHO + dump(config),
        "keys.plan.yaml": CABECALHO + dump(plano),
        "politica_de_tools.yaml": CABECALHO + CABECALHO_POLITICA + dump(politica),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--catalog", default="catalog", type=Path)
    parser.add_argument("--out", default="gateway", type=Path)
    parser.add_argument("--check", action="store_true", help="falha se os arquivos gerados estiverem desatualizados")
    args = parser.parse_args(argv)
    try:
        arquivos = renderizar(*compilar(args.catalog))
    except CatalogoInvalido as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1

    desatualizados = []
    for nome, conteudo in arquivos.items():
        destino = args.out / nome
        if args.check:
            if not destino.is_file() or destino.read_text(encoding="utf-8") != conteudo:
                desatualizados.append(str(destino))
        else:
            args.out.mkdir(parents=True, exist_ok=True)
            destino.write_text(conteudo, encoding="utf-8")
            print(f"gerado: {destino}")
    if desatualizados:
        print("ERRO: gerados desatualizados (rode `make generate`): " + ", ".join(desatualizados), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
