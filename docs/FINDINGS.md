# FINDINGS — pesquisa e spike

Data da pesquisa: 2026-11-29. Versões testadas:

| Componente | Versão |
|---|---|
| LiteLLM (imagem) | `ghcr.io/berriai/litellm:v1.110.4` |
| SDK MCP Python | `mcp==2.3.0` |
| Claude Code | 2.1.332 |
| Petstore v3 | spec `1.0.27`, OpenAPI `3.0.4` |

## 1. API pública

- `https://petstore3.swagger.io/api/v3/openapi.json` respondeu 200 (~1,1 s); GETs ~0,55 s.
- **Sandbox compartilhado e volátil.** No dia da pesquisa `GET /user/user1` → 404,
  `user2` e `theUser` → 200. Decisão: o cliente de teste é `user2`
  (configurável por `CUSTOMER_SUB`). Pode sumir a qualquer momento.
- `GET /store/inventory` devolveu `{"approved":57,"delivered":50}`: as chaves de status
  dependem do que outros usuários gravaram. "Quantos vendidos" deve ser respondido por
  `findByStatus?status=sold`.
- `servers` da spec original é relativo (`/api/v3`); a spec curada usa URL absoluta.

## 2. LiteLLM — o que a documentação diz

Fontes: [MCP Gateway](https://docs.litellm.ai/docs/mcp),
[MCP a partir de OpenAPI](https://docs.litellm.ai/docs/mcp_openapi),
[Controle de acesso MCP](https://docs.litellm.ai/docs/mcp_control),
[releases](https://github.com/BerriAI/litellm/releases).
Também li o código-fonte da tag `v1.110.4` (`litellm/proxy/mcp_server/`).

- **Config:** `mcp_servers.<nome>` com `url`, `transport` (`http` é o padrão no
  config.yaml), `description`, `auth_type` (`none`, `api_key`, `bearer_token`, `basic`,
  `authorization`, `oauth2`, ...) + `auth_value`, `extra_headers` (lista de **nomes** de
  headers a repassar do cliente), `static_headers` (mapa fixo), `access_groups`,
  `allow_all_keys`, `allowed_tools` / `disallowed_tools`.
- **OpenAPI:** `url` (base da API) + `spec_path` (arquivo ou URL). "LiteLLM will fetch
  the spec and load all endpoints as tools" → a curadoria tem de estar no arquivo.
  "Each operation's `operationId` becomes the tool name". No código,
  `sanitize_openapi_tool_name` troca `[^a-zA-Z0-9_-]` por `_` e **converte para
  minúsculas** — snake_case passa intacto.
- **Prefixo:** `MCP_TOOL_PREFIX_SEPARATOR` com padrão `-` (`utils.py`), exemplo da doc
  `github_mcp-search_issues`. Nomes de servidor seguem SEP-986 e não podem conter o
  separador. `LITELLM_USE_SHORT_MCP_TOOL_PREFIX` troca o prefixo por um id curto.
- **Endpoints:** `/mcp/` (todos os servidores permitidos à key), `/{server}/mcp`,
  `/{access_group}/mcp`, `/{a,b}/mcp`; ou header `x-mcp-servers` em `/mcp/`.
  REST sem LLM: `/mcp-rest/tools/list`, `/mcp-rest/tools/call`.
- **Auth do cliente:** `x-litellm-api-key: Bearer sk-...`.
- **Repasse de headers:** `extra_headers` (por servidor) ou `x-mcp-{server}-{header}`
  enviado pelo cliente. No código há caminho específico para servidores OpenAPI
  (`_openapi_forwarded_extra_headers` + contextvar `request_extra_headers`), o que indica
  que o repasse vale também para `spec_path`. `static_headers` vence o header do cliente.
- **Permissões por key/team:** `object_permission: {mcp_servers: [...],
  mcp_access_groups: [...], mcp_tool_permissions: {<server>: [<tools>]}}` em
  `/key/generate` e `/team/new`. Sem lista em nenhum nível → acesso a tudo;
  `general_settings.require_key_mcp_access_defined: true` faz key sem lista não ver nada;
  `"no-mcp-servers"` nega tudo. `allow_all_keys: true` torna o servidor público.
- **Prompts/resources:** a doc lista como suportados; o código registra handlers
  `prompts/list` e `prompts/get` que agregam dos servidores.

## 3. SDK oficial de MCP para Python (2.3.0)

Fontes: [repositório](https://github.com/modelcontextprotocol/python-sdk),
[guia de migração v1→v2](https://py.sdk.modelcontextprotocol.io/migration/) e o código
instalado.

- `FastMCP` virou `MCPServer` (`mcp.server.mcpserver`); `mcp.server.fastmcp` não existe.
- `stateless_http` / `json_response` saíram do construtor e vão em
  `streamable_http_app(...)`. O lifespan do app hospedeiro precisa rodar
  `mcp.session_manager.run()`.
- Erro que o modelo deve ler: `ToolError` (`mcp.server.mcpserver.exceptions`) →
  `is_error=True`. Outra exceção vira "Error executing tool <nome>".
- `Context.headers` expõe os headers HTTP da requisição dentro da tool.
- `ToolAnnotations` com campos snake_case (`read_only_hint`, `destructive_hint`,
  `idempotent_hint`, `open_world_hint`); no fio, camelCase.
- Cliente: `streamablehttp_client` foi removido → `streamable_http_client(url,
  http_client=httpx2.AsyncClient(headers=...))`; o SDK usa `httpx2`, não `httpx`.
  `Client(transport)` aceita esse transporte. `call_tool` devolve `CallToolResult`
  (`is_error`, `structured_content`).
- Proteção contra DNS rebinding fica **desligada** se `transport_security` não for
  passado; ligamos com `allowed_hosts` explícitos.

## 4. Claude Code — servidores MCP HTTP

Fonte: [Claude Code MCP](https://code.claude.com/docs/en/mcp).

- `claude mcp add --transport http <nome> <url> --header "K: V"` (`-t`, `-H`), escopo
  com `-s local|project|user`.
- `.mcp.json` aceita `${VAR}` e `${VAR:-default}` em `url` e `headers`. Variável ausente
  sem default: carrega e avisa em `claude mcp list`. Alguns nomes de credencial
  (`ANTHROPIC_API_KEY` etc.) são lidos como vazios — usamos nomes próprios
  (`AGENT_HUB_KEY`, `AGENT_HUB_CUSTOMER_TOKEN`).
- Servidores de `.mcp.json` (escopo projeto) pedem aprovação na sessão interativa.

## 5. Ambiente

- `cryptography>=49` não publica wheel para macOS x86_64; restringimos para `<49` só
  nessa plataforma (`constraint-dependencies` no `pyproject.toml`).

## 6. Checklist do spike

_A verificar no container._
