"""CLI do Agent Hub para quem mantém o catálogo.

    ./hub import-openapi --domain <dominio> --spec <url|arquivo> --operation <operationId>
    ./hub lint

Uso direto: python -m catalog_tools.hub <comando> ...
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from catalog_tools import lint
from catalog_tools.importar_openapi import ErroDeImportacao, importar


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hub", description=__doc__.splitlines()[0])
    parser.add_argument("--catalog", default="catalog", type=Path)
    comandos = parser.add_subparsers(dest="comando", required=True)

    imp = comandos.add_parser("import-openapi", help="rascunho de manifesto a partir de uma operação OpenAPI")
    imp.add_argument("--domain", required=True, help="domínio de destino (catalog/domains/<dominio>)")
    imp.add_argument("--spec", required=True, help="URL ou arquivo da spec OpenAPI (JSON ou YAML)")
    imp.add_argument("--operation", required=True, help="operationId da operação")
    imp.add_argument("--name", help="nome da tool (padrão: operationId em snake_case)")
    imp.add_argument("--out", type=Path, help="arquivo de saída (padrão: catalog/domains/<dominio>/tools/<nome>.yaml)")
    imp.add_argument("--force", action="store_true", help="sobrescreve o arquivo se existir")

    comandos.add_parser("lint", help="as 12 regras do manifesto (o mesmo que `make lint`, sem o gerador)")

    args = parser.parse_args(argv)
    if args.comando == "lint":
        return lint.main(["--catalog", str(args.catalog)])
    try:
        destino = importar(args.catalog, args.domain, args.spec, args.operation, nome=args.name,
                           saida=args.out, sobrescrever=args.force)
    except ErroDeImportacao as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    print(f"rascunho: {destino}")
    print("Próximo passo: cure o rascunho (descrição, examples, response, cada # REVISAR) até `./hub lint` passar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
