"""Emite um token de cliente (x-customer-token) assinado com IDENTITY_HMAC_SECRET.

No mundo real quem emite é o IdP/BFF da empresa depois do login do cliente;
aqui é um script para o laboratório.

Uso: python -m scripts.make_customer_token [--sub user2] [--ttl 86400]
"""

from __future__ import annotations

import argparse
import os

from domain_adapters.common.identity import emitir_token
from scripts._comum import carregar_env, exigir


def main(argv: list[str] | None = None) -> int:
    carregar_env()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sub", default=os.environ.get("CUSTOMER_SUB", "user2"), help="usuário (cliente)")
    parser.add_argument("--ttl", type=int, default=86400, help="validade em segundos")
    args = parser.parse_args(argv)
    exigir("IDENTITY_HMAC_SECRET")
    print(emitir_token(args.sub, os.environ["IDENTITY_HMAC_SECRET"], ttl_segundos=args.ttl))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
