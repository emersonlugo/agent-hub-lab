"""Compila o catálogo para a config do gateway (LiteLLM).

Entrada: catalog/domains/<dominio>/ (domain.yaml + tools/*.yaml) e catalog/consumers/*.yaml.
Saída:   gateway/config.yaml   -> lido pelo LiteLLM (ninguém edita à mão)
         gateway/keys.plan.yaml -> permissões por consumidor, usado por scripts/bootstrap_keys.py
         gateway/politica_de_tools.yaml -> leitura|escrita por tool prefixada, usado pelos agentes

Todo domínio é servido pelo Tool Runtime (serviço domain-adapters), por URL: o gateway
não usa mais `spec_path`. Privilégio mínimo em camadas:
- cada domínio vira até dois servidores no gateway: <dominio> (tools read) e
  <dominio>_escrita (tools write), cada um num endpoint próprio do runtime;
- access groups são capacidades (leitura_<dominio>, escrita_<dominio>), não consumidores:
  uma key com só o grupo de leitura nunca enxerga uma tool de escrita;
- mcp_tool_permissions restringe tool a tool, por cima dos grupos.

A config do gateway não lista tools (`allowed_tools`): o runtime é a fonte delas. Assim
uma tool nova num domínio existente só muda o plano de keys, e `make reload` a publica
sem reiniciar o gateway ("Decisões" de docs/TOOL_MANIFEST_SPEC.md, D3).

Uso: python -m catalog_tools.generate_gateway_config [--catalog catalog] [--out gateway] [--check]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from catalog_tools.lint import carregar_e_validar
from catalog_tools.manifesto import Catalogo

HEADER_DE_IDENTIDADE = "x-customer-token"
RUNTIME_URL = "http://domain-adapters:8000"
SECRET_ENV_DO_RUNTIME = "ADAPTERS_SERVICE_TOKEN"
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


def grupo_de_acesso(dominio: str, acesso: str) -> str:
    # Grupo = capacidade, não consumidor: incluir um consumidor não muda a config do gateway.
    # O nome também aparece em URL (/<grupo>/mcp), então nada de "-"; e o prefixo evita
    # colidir com o nome de um servidor (loja_escrita é servidor, escrita_loja é grupo).
    return f"{ROTULO[acesso]}_{dominio}"


def carregar(catalog: Path) -> Catalogo:
    catalogo, problemas = carregar_e_validar(catalog)
    if problemas:
        raise CatalogoInvalido([str(p) for p in problemas])
    return catalogo


def compilar(catalog: Path, runtime_url: str = RUNTIME_URL) -> tuple[dict, dict, dict]:
    """Valida o catálogo e devolve (config do gateway, plano de keys, política de tools).

    Levanta CatalogoInvalido."""
    catalogo = carregar(catalog)
    servidores: dict[str, dict] = {}
    politica: dict[str, str] = {}
    for nome_servidor, (dominio, acesso) in sorted(catalogo.servidores().items()):
        descricao = f"Escritas do domínio {dominio.nome}. " * (acesso == "write") + dominio.spec["description"]
        servidor: dict = {
            "description": descricao,
            "url": f"{runtime_url}/{nome_servidor}/mcp",
            "transport": "http",
            "auth_type": "bearer_token",
            "auth_value": f"os.environ/{SECRET_ENV_DO_RUNTIME}",
        }
        if dominio.exige_identidade:
            # header de identidade do cliente, repassado do agente ao runtime
            servidor["extra_headers"] = [HEADER_DE_IDENTIDADE]
        servidor |= {"access_groups": [grupo_de_acesso(dominio.nome, acesso)], "allow_all_keys": False}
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
    for consumidor in sorted(catalogo.consumidores, key=lambda c: c.nome):
        # access: read -> só o servidor de leitura; access: write -> leitura e escrita
        grupos: list[str] = []
        tools_por_servidor: dict[str, list[str]] = {}
        for nome, concedido in sorted(consumidor.dominios.items()):
            dominio = catalogo.dominios[nome]
            for nome_servidor, acesso in dominio.servidores().items():
                if acesso == "read" or concedido == "write":
                    grupos.append(grupo_de_acesso(nome, acesso))
                    tools_por_servidor[nome_servidor] = dominio.tools_de(acesso)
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
    "# Defesa em profundidade para os agentes: o runtime já anota cada tool (readOnlyHint),\n"
    "# e o agente roda direto só se nenhuma fonte disser escrita; fora da lista, pede confirmação.\n"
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
