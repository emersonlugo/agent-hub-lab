"""Cria as virtual keys dos consumidores a partir de gateway/keys.plan.yaml.

Idempotente: se a key do consumidor (key_alias) já existe, ela é apagada e
recriada com as permissões do plano. As keys vão para .keys/<consumidor>.key,
que está no .gitignore.

`--sincronizar` (usado pelo `make reload`) só atualiza as permissões das keys que já
existem, com POST /key/update: a key não muda e quem a usa não precisa de nada.

Uso: python -m scripts.bootstrap_keys [--only claude-code lucy] [--sincronizar]
"""

from __future__ import annotations

import argparse
import os
import sys

import httpx
import yaml

from scripts._comum import PASTA_KEYS, RAIZ, carregar_env, exigir, gateway_url, salvar_key

PLANO = RAIZ / "gateway" / "keys.plan.yaml"


def criar_key(http: httpx.Client, alias: str, consumidor: dict) -> str:
    http.post("/key/delete", json={"key_aliases": [alias]})  # 404 se não existir: tudo bem
    resposta = http.post(
        "/key/generate",
        json={
            "key_alias": alias,
            "object_permission": consumidor["object_permission"],
            "metadata": {"origem": "agent-hub-lab/catalog", "servidores": consumidor["servidores"]},
        },
    )
    if resposta.status_code != 200:
        sys.exit(f"ERRO ao criar key de {alias!r}: {resposta.status_code} {resposta.text[:300]}")
    return resposta.json()["key"]


def _cliente_admin() -> httpx.Client:
    headers = {"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}"}
    return httpx.Client(base_url=gateway_url(), headers=headers, timeout=30)


def sincronizar(plano_arquivo=PLANO) -> int:
    """Atualiza as permissões de cada key existente para as do plano, sem trocar a key."""
    carregar_env()
    exigir("LITELLM_MASTER_KEY")
    plano = yaml.safe_load(open(plano_arquivo, encoding="utf-8"))["consumidores"]
    falhas = 0
    with _cliente_admin() as http:
        for nome, consumidor in sorted(plano.items()):
            arquivo = PASTA_KEYS / f"{nome}.key"
            if not arquivo.is_file():
                print(f"key de {nome:<12} -> sem .keys/{nome}.key; rode `make keys`")
                continue
            resposta = http.post("/key/update", json={
                "key": arquivo.read_text(encoding="utf-8").strip(),
                "object_permission": consumidor["object_permission"],
                "metadata": {"origem": "agent-hub-lab/catalog", "servidores": consumidor["servidores"]},
            })
            if resposta.status_code != 200:
                falhas += 1
                print(f"key de {nome:<12} -> ERRO {resposta.status_code} {resposta.text[:200]}")
                continue
            tools = consumidor["object_permission"]["mcp_tool_permissions"]
            print(f"key de {nome:<12} -> permissões sincronizadas ({'; '.join(f'{s}: {len(t)}' for s, t in tools.items())})")
    return 1 if falhas else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="cria virtual keys a partir do keys.plan.yaml")
    parser.add_argument("--plan", default=PLANO)
    parser.add_argument("--only", nargs="*", help="consumidores a criar (padrão: todos)")
    parser.add_argument("--sincronizar", action="store_true", help="só atualiza as permissões das keys existentes")
    args = parser.parse_args(argv)
    if args.sincronizar:
        return sincronizar(args.plan)

    carregar_env()
    exigir("LITELLM_MASTER_KEY")
    plano = yaml.safe_load(open(args.plan, encoding="utf-8"))["consumidores"]
    escolhidos = args.only or sorted(plano)
    desconhecidos = set(escolhidos) - set(plano)
    if desconhecidos:
        sys.exit(f"ERRO: consumidor(es) fora do plano: {', '.join(sorted(desconhecidos))}")

    with _cliente_admin() as http:
        for nome in escolhidos:
            consumidor = plano[nome]
            key = criar_key(http, consumidor["key_alias"], consumidor)
            arquivo = salvar_key(nome, key)
            tools = consumidor["object_permission"]["mcp_tool_permissions"]
            resumo = "; ".join(f"{srv}: {', '.join(t)}" for srv, t in tools.items())
            print(f"key de {nome:<12} -> {arquivo.relative_to(RAIZ)}  ({resumo})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
