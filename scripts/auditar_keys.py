"""Audita as virtual keys do gateway contra gateway/keys.plan.yaml.

Uma key criada à mão (pela UI ou pela API) foge do catálogo: pode ter grupo de escrita
sem aprovação, servidores concedidos direto ou tools a mais. Este script lista as keys
pela API de admin e aponta:
- key sem alias ou com alias fora do plano;
- alias repetido;
- grupos ou tools diferentes do plano;
- servidores ou toolsets concedidos direto (fora do modelo de grupos por capacidade);
- consumidor do plano sem key (só aviso).

Uso: python -m scripts.auditar_keys   (sai com 1 se houver divergência)
"""

from __future__ import annotations

import os
import sys
from collections import Counter

import httpx
import yaml

from scripts._comum import RAIZ, carregar_env, exigir, gateway_url

PLANO = RAIZ / "gateway" / "keys.plan.yaml"


def _normalizar(permissao: dict | None) -> dict:
    permissao = permissao or {}
    return {
        "grupos": sorted(permissao.get("mcp_access_groups") or []),
        "tools": {srv: sorted(t) for srv, t in sorted((permissao.get("mcp_tool_permissions") or {}).items())},
        "diretos": sorted(permissao.get("mcp_servers") or []) + sorted(permissao.get("mcp_toolsets") or []),
    }


def auditar(chaves: list[dict], plano: dict) -> tuple[list[str], list[str]]:
    """Devolve (divergências, avisos). `chaves` no formato de /key/list com return_full_object."""
    divergencias: list[str] = []
    contagem = Counter(c.get("key_alias") for c in chaves)
    for chave in chaves:
        alias = chave.get("key_alias")
        if not alias or alias not in plano:
            divergencias.append(f"key {alias or chave.get('key_name') or '?'}: fora do plano (criada à mão?)")
            continue
        if contagem[alias] > 1:
            divergencias.append(f"key {alias}: alias repetido ({contagem[alias]} keys)")
        atual, esperado = _normalizar(chave.get("object_permission")), _normalizar(plano[alias]["object_permission"])
        if atual["diretos"]:
            divergencias.append(f"key {alias}: servidores/toolsets concedidos direto {atual['diretos']}")
        if atual["grupos"] != esperado["grupos"]:
            divergencias.append(f"key {alias}: grupos {atual['grupos']} ≠ plano {esperado['grupos']}")
        if atual["tools"] != esperado["tools"]:
            divergencias.append(f"key {alias}: tools {atual['tools']} ≠ plano {esperado['tools']}")
    avisos = [f"consumidor {nome}: sem key (rode `make keys`)" for nome in sorted(set(plano) - set(contagem))]
    return divergencias, avisos


def listar_keys(http: httpx.Client) -> list[dict]:
    chaves, pagina = [], 1
    while True:
        resposta = http.get(
            "/key/list",
            params={"return_full_object": "true", "include_object_permission": "true", "size": 100, "page": pagina},
        )
        resposta.raise_for_status()
        corpo = resposta.json()
        chaves.extend(corpo.get("keys") or [])
        if pagina >= (corpo.get("total_pages") or 1):
            return chaves
        pagina += 1


def auditar_gateway() -> tuple[list[str], list[str]]:
    carregar_env()
    exigir("LITELLM_MASTER_KEY")
    plano = yaml.safe_load(PLANO.read_text(encoding="utf-8"))["consumidores"]
    headers = {"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}"}
    with httpx.Client(base_url=gateway_url(), headers=headers, timeout=30) as http:
        return auditar(listar_keys(http), plano)


def main() -> int:
    divergencias, avisos = auditar_gateway()
    for aviso in avisos:
        print(f"[AVISO] {aviso}")
    for divergencia in divergencias:
        print(f"[DIVERGE] {divergencia}")
    print("AUDITORIA OK: keys iguais ao plano" if not divergencias else f"AUDITORIA FALHOU ({len(divergencias)})")
    return 1 if divergencias else 0


if __name__ == "__main__":
    sys.exit(main())
