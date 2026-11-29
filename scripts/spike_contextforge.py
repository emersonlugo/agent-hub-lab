"""Spike ContextForge v1.1.1 (docs/SPIKE_CONTEXTFORGE.md): registra tools REST e testa os requisitos.

Uso (com `docker compose --profile spike up -d contextforge`):
    CF_TOKEN=<token de admin> .venv/bin/python -m scripts.spike_contextforge > evidencia.txt
A saída é a evidência do relatório. Apaga e recria as tools e o servidor virtual do spike.
"""
import asyncio
import json
import os
from pathlib import Path

import httpx

from agent.conexao import conectar

BASE = "http://127.0.0.1:4444"
TOKEN = os.environ["CF_TOKEN"]
H = {"Authorization": f"Bearer {TOKEN}"}
PET = "https://petstore3.swagger.io/api/v3"


def mostrar(titulo, valor):
    print(f"\n=== {titulo}\n{valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False, indent=1)[:1500]}")


def main_sync(http):
    for t in http.get("/tools", params={"limit": 0}).json() or []:
        http.delete(f"/tools/{t['id']}")
    listar = {
        "name": "listar_pets_disponiveis",
        "description": "Lista pets por situação de venda. Use quando o cliente perguntar quais pets estão disponíveis, reservados ou vendidos.",
        "url": f"{PET}/pet/findByStatus",
        "integration_type": "REST",
        "request_type": "GET",
        "input_schema": {"type": "object", "additionalProperties": False, "properties": {
            "status": {"type": "string", "enum": ["available", "pending", "sold"], "default": "available"}}},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False},
        "jsonpath_filter": "[.[] | {id: .id, nome: .name, categoria: .category.name}] | .[:20]",
    }
    perfil = {
        "name": "meu_perfil",
        "description": "Dados do cadastro do cliente autenticado (usuário, nome e situação). Use quando o cliente perguntar sobre o próprio cadastro.",
        "url": f"{PET}/user/{{username}}",
        "integration_type": "REST",
        "request_type": "GET",
        "input_schema": {"type": "object", "required": ["username"], "properties": {"username": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
        "jsonpath_filter": "{usuario: .username, nome: ((.firstName // \"\") + \" \" + (.lastName // \"\")), situacao: .userStatus}",
    }
    pedido = {
        "name": "criar_pedido",
        "description": "Cria um pedido de compra de um pet. AÇÃO DE ESCRITA: só chame depois de o cliente confirmar.",
        "url": f"{PET}/store/order",
        "integration_type": "REST",
        "request_type": "POST",
        "input_schema": {"type": "object", "required": ["petId", "quantity"], "properties": {
            "petId": {"type": "integer", "minimum": 1}, "quantity": {"type": "integer", "minimum": 1, "maximum": 10}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    }
    ids = {}
    for tool in (listar, perfil, pedido):
        r = http.post("/tools", json={"tool": tool, "visibility": "public"})
        mostrar(f"POST /tools {tool['name']} -> {r.status_code}", r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:300])
        ids[tool["name"]] = r.json().get("id")
    for s in http.get("/servers").json() or []:
        if s.get("name") == "spike-petstore":
            http.delete(f"/servers/{s['id']}")
    r = http.post("/servers", json={"server": {"name": "spike-petstore", "description": "spike", "associated_tools": list(ids.values())}, "visibility": "public"})
    mostrar(f"POST /servers -> {r.status_code}", {k: r.json().get(k) for k in ("id", "name", "associatedTools")})
    return r.json()["id"], ids


async def mcp(servidor_id):
    url = f"{BASE}/servers/{servidor_id}/mcp"
    async with conectar(url, H) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        mostrar("1/5 tools/list (nome, inputSchema, annotations)", {n: {"inputSchema": t.input_schema, "annotations": t.annotations.model_dump(exclude_none=True) if t.annotations else None} for n, t in tools.items()})
        nome = lambda base: next(n for n in tools if n.endswith(base.replace("_", "-")))  # noqa: E731
        casos = [
            ("3 projeção (jq) e recorte", nome("listar_pets_disponiveis"), {"status": "sold"}),
            ("4 erro: enum inválido", nome("listar_pets_disponiveis"), {"status": "vendido"}),
            ("4 erro: argumento a mais", nome("listar_pets_disponiveis"), {"status": "sold", "cliente": "outro"}),
            ("2 identidade: username vem do LLM", nome("meu_perfil"), {"username": "theUser"}),
            ("4 erro: 404 da API", nome("meu_perfil"), {"username": "nao-existe-xyz"}),
            ("6 escrita 1", nome("criar_pedido"), {"petId": 10, "quantity": 1}),
            ("6 escrita 2 (mesmos args: replay?)", nome("criar_pedido"), {"petId": 10, "quantity": 1}),
        ]
        for titulo, tool, args in casos:
            r = await c.call_tool(tool, args)
            mostrar(f"{titulo}: {tool} {args}", {"is_error": r.is_error, "text": (r.content[0].text if r.content else "")[:500], "structured": r.structured_content})


def main():
    with httpx.Client(base_url=BASE, headers=H, timeout=60) as http:
        servidor_id, _ = main_sync(http)
        asyncio.run(mcp(servidor_id))
        exp = http.get("/v1/admin/export/configuration", params={"types": "tools,servers"})
        mostrar(f"7 GET /v1/admin/export/configuration -> {exp.status_code}", {k: (v if k != "entities" else {t: len(e) for t, e in v.items()}) for k, v in exp.json().items()} if exp.status_code == 200 else exp.text[:300])
        if exp.status_code == 200:
            Path(os.environ.get("CF_EXPORT", "contextforge-export.json")).write_text(json.dumps(exp.json(), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
