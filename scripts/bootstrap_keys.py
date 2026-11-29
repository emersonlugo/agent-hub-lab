"""Cria as virtual keys dos consumidores a partir de gateway/keys.plan.yaml.

Idempotente: se a key do consumidor (key_alias) já existe, ela é apagada e
recriada com as permissões do plano. As keys vão para .keys/<consumidor>.key,
que está no .gitignore.

Uso: python -m scripts.bootstrap_keys [--only claude-code lucy]
"""

from __future__ import annotations

import argparse
import os
import sys

import httpx
import yaml

from scripts._comum import RAIZ, carregar_env, exigir, gateway_url, salvar_key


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="cria virtual keys a partir do keys.plan.yaml")
    parser.add_argument("--plan", default=RAIZ / "gateway" / "keys.plan.yaml")
    parser.add_argument("--only", nargs="*", help="consumidores a criar (padrão: todos)")
    args = parser.parse_args(argv)

    carregar_env()
    exigir("LITELLM_MASTER_KEY")
    plano = yaml.safe_load(open(args.plan, encoding="utf-8"))["consumidores"]
    escolhidos = args.only or sorted(plano)
    desconhecidos = set(escolhidos) - set(plano)
    if desconhecidos:
        sys.exit(f"ERRO: consumidor(es) fora do plano: {', '.join(sorted(desconhecidos))}")

    headers = {"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}"}
    with httpx.Client(base_url=gateway_url(), headers=headers, timeout=30) as http:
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
