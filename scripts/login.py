"""Login do cliente no IdP do laboratório e emissão de headers para o hub.

Modos:
  python -m scripts.login --perfil claude-code                 # device flow (navegador)
  python -m scripts.login --perfil claude-code --metodo senha  # SÓ LAB: senha do .env
  python -m scripts.login --perfil claude-code --token         # imprime o access token
  python -m scripts.login --perfil claude-code --headers       # JSON para o headersHelper

`--headers` é o que o Claude Code roda a cada conexão (scripts/claude_code_headers.sh):
devolve a virtual key do consumidor (.keys/<consumidor>.key) e um access token
válido, renovado com o refresh token offline quando preciso. Nada disso fica no
~/.claude.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from scripts._comum import PASTA_KEYS, carregar_env
from scripts._idp import CLIENTE_AUTOMACAO, CLIENTE_CLI, ErroDeLogin, ler_sessao, login_por_dispositivo
from scripts._idp import salvar_sessao, token_de_acesso, token_por_senha


def main(argv: list[str] | None = None) -> int:
    carregar_env()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--perfil", required=True, help="nome da sessão local (ex.: claude-code, assistente)")
    parser.add_argument("--metodo", choices=["dispositivo", "senha"], default="dispositivo")
    parser.add_argument("--usuario", default=os.environ.get("CUSTOMER_SUB", "theUser"), help="só para --metodo senha")
    parser.add_argument("--se-preciso", action="store_true", help="não faz login se a sessão ainda renova")
    saida = parser.add_mutually_exclusive_group()
    saida.add_argument("--token", action="store_true", help="imprime um access token válido")
    saida.add_argument("--headers", action="store_true", help="imprime os headers do hub em JSON")
    parser.add_argument("--consumidor", help="virtual key a usar em --headers (padrão: o perfil)")
    args = parser.parse_args(argv)

    try:
        if args.token or args.headers:
            token = token_de_acesso(args.perfil)
            if args.token:
                print(token)
                return 0
            arquivo = PASTA_KEYS / f"{args.consumidor or args.perfil}.key"
            if not arquivo.is_file():
                raise ErroDeLogin(f"key {arquivo.name} não encontrada; rode `make keys`")
            key = arquivo.read_text(encoding="utf-8").strip()
            print(json.dumps({"x-litellm-api-key": f"Bearer {key}", "x-customer-token": token}))
            return 0

        if args.se_preciso and ler_sessao(args.perfil):
            try:
                token_de_acesso(args.perfil, renovar=True)  # confirma no IdP, não no cache
                print(f"sessão de {args.perfil!r} válida; nada a fazer", file=sys.stderr)
                return 0
            except ErroDeLogin:
                pass  # refresh vencido ou revogado: faz login de novo
        if args.metodo == "senha":
            tokens, cliente = token_por_senha(args.usuario, offline=True), CLIENTE_AUTOMACAO
        else:
            tokens, cliente = login_por_dispositivo(), CLIENTE_CLI
        salvar_sessao(args.perfil, tokens, cliente)
        print(f"login ok: sessão {args.perfil!r} em .keys/{args.perfil}.sessao.json", file=sys.stderr)
        return 0
    except ErroDeLogin as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
