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

Todos os testes abaixo rodaram em 2026-11-29 contra `ghcr.io/berriai/litellm:v1.110.4`
no compose deste repositório, com cliente `mcp==2.3.0`. Os scripts de evidência estão em
`scripts/smoke_test.py` e `scripts/bench_latencia.py`; os experimentos pontuais estão
descritos abaixo com o resultado observado.

### 1. O `operationId` vira o nome da tool? Só as operações da spec curada entram?

- **Doc:** "Each operation's `operationId` becomes the tool name" e "LiteLLM will fetch
  the spec and load all endpoints as tools".
- **Container:** **sim e sim.** `tools/list` em `/mcp/` devolveu exatamente
  `catalogo-listar_pets_por_status`, `catalogo-buscar_pet_por_id` e
  `catalogo-consultar_estoque`. Para contraste, um gateway temporário com a spec
  **original** carregou **19** tools, inclusive escritas e `/user` (`original-addpet`,
  `original-deleteuser`, `original-getuserbyname`...). Os nomes foram para **minúsculas**
  (`getPetById` → `getpetbyid`), conforme `sanitize_openapi_tool_name`. Conclusão: a
  curadoria tem de estar no arquivo; o gerador ainda põe `allowed_tools` como segunda camada.
- **Surpresa:** a descrição da tool é `summary` quando ele existe; `description` só
  entra sem `summary` (`openapi_to_mcp_generator.py`:
  `operation.get("summary", operation.get("description", ...))`). Antes da correção, o
  LLM recebia "Lista pets por situação". **Contorno:** o lint proíbe `summary`.
- **Limitação:** tools geradas de OpenAPI saem **sem `annotations`** (o registro local de
  tools não aceita o campo). Ver item "Limitações" no README.

### 2. `extra_headers` repassa `x-customer-token`? Aos servidores por URL e aos de `spec_path`?

- **Doc:** `extra_headers` é a lista de headers do cliente que o LiteLLM repassa; a doc de
  OpenAPI não fala de headers.
- **Container, servidor por URL (`loja`):** **sim.** `loja-meu_perfil` com token válido
  devolveu o perfil de `user2`; com token falso, "cliente não autenticado" (smoke test).
- **Container, `spec_path`:** **sim.** Gateway temporário com servidor `eco` (spec_path
  apontando para um servidor que devolve os headers recebidos) e `extra_headers:
  [x-customer-token]`. O upstream recebeu `x-customer-token`; **não** recebeu
  `x-litellm-api-key` nem um header fora da lista (`x-outro-header`). Headers que chegaram:
  `accept, accept-encoding, connection, host, user-agent, x-customer-token`.
- **Também funciona:** o cliente enviar `x-mcp-<servidor>-<header>`
  (`x-mcp-eco-x-customer-token: ...` chegou como `x-customer-token`). Por isso o nível 0
  não declara `extra_headers` (não repassamos identidade a quem não precisa), mas um
  cliente ainda consegue empurrar headers próprios via `x-mcp-<servidor>-*`.
- **Achado de segurança:** `x-mcp-loja-authorization: Bearer falso` enviado pelo cliente
  **substitui** o `auth_value` do servidor. O adaptador recusou (401), porque o cliente
  não conhece o token de serviço, então não há escalada. Mas a mensagem de erro devolvida
  ao cliente expõe a URL interna (`http://domain-adapters:8000/loja/mcp`). Ver
  "Limitações" no README.
- `auth_value: os.environ/ADAPTERS_SERVICE_TOKEN` é resolvido pelo LiteLLM: o segredo
  não fica no arquivo gerado.

### 3. Formato das permissões de MCP por key

- **Doc:** `object_permission: {mcp_servers, mcp_access_groups, mcp_tool_permissions}`.
- **Container** (keys criadas via `/key/generate` e testadas com `tools/list` e `tools/call`):

| Variante de `object_permission` | `tools/list` em `/mcp/` | `loja-criar_pedido` |
|---|---|---|
| `mcp_servers: [catalogo, loja]` + `mcp_tool_permissions: {loja: [resumo_da_loja, meu_perfil]}` | catálogo + 2 da loja | bloqueada: "Tool 'criar_pedido' is not allowed for your key/team on server 'loja'" |
| `mcp_access_groups: [consumidor_lucy]` + mesmas tools | catálogo + 2 da loja | bloqueada (mesma mensagem) |
| `mcp_servers` + tools **com prefixo** (`loja-meu_perfil`) | **só o catálogo** (a loja some inteira) | bloqueada |
| só `mcp_servers: [catalogo]` | só o catálogo | "User not allowed to call this tool." |
| só `mcp_access_groups: [consumidor_lucy]` | **todas**, inclusive `criar_pedido` | liberada no gateway |
| sem `object_permission` | **HTTP 403** "The key has no MCP servers granted..." (efeito de `require_key_mcp_access_defined: true`) | — |

- **Formato adotado** (`gateway/keys.plan.yaml` → `scripts/bootstrap_keys.py`):
  `mcp_access_groups: [consumidor_<nome>]` + `mcp_tool_permissions` com **nomes sem
  prefixo**. O access group liga a key aos servidores declarados no catálogo; a lista de
  tools é o que tira a escrita de quem é só-leitura. Nome com prefixo não dá erro: zera as
  tools do servidor em silêncio. O gerador tem teste para isso.
- **Atualizado na seção 8:** grupos por capacidade (`leitura_<dominio>`, `escrita_<dominio>`)
  e escrita num servidor próprio. A linha "só `mcp_access_groups` → todas" deixou de ser
  um risco de escrita.

### 4. O gateway repassa `prompts/get`?

- **Doc:** lista Prompts como operação suportada.
- **Container:** **sim.** O adaptador expõe o prompt `atendimento_loja`; via gateway,
  `prompts/list` devolveu `loja-atendimento_loja` (prefixado), tanto em `/mcp/` quanto em
  `/loja/mcp`, e `prompts/get` com o argumento `objetivo` devolveu o texto renderizado.
  Observação: o texto do prompt cita as tools sem prefixo (`meu_perfil`); o agente as vê
  como `loja-meu_perfil`.

### 5. Formato do prefixo em `/mcp/` e em `/{server}/mcp`

- **Doc:** `<servidor>-<tool>` (separador `MCP_TOOL_PREFIX_SEPARATOR`, padrão `-`).
- **Container:** o prefixo é **sempre** `<servidor>-<tool>`, inclusive quando o endpoint já
  escolhe um único servidor:

| Endpoint | Tools (key `assistente`) |
|---|---|
| `/mcp/` | `catalogo-*` (3) + `loja-*` (3) |
| `/catalogo/mcp` | `catalogo-buscar_pet_por_id`, `catalogo-consultar_estoque`, `catalogo-listar_pets_por_status` |
| `/loja/mcp` | `loja-criar_pedido`, `loja-meu_perfil`, `loja-resumo_da_loja` |
| `/catalogo,loja/mcp` | as 6 |
| `/consumidor_assistente/mcp` (access group) | as 6 |
| `/mcp/catalogo` | as 3 do catálogo (também funciona) |

### 6. Latência do hop do gateway

`make bench`: cliente MCP rodando **dentro da rede do compose** (imagem do adaptador),
sessão aberta e aquecida (5 chamadas), depois N chamadas sequenciais de `tools/call`.
Máquina: Docker Desktop no macOS (x86_64, 12 CPUs, 8 GB para a VM).

| Cenário | Caminho | n | p50 (ms) | p95 (ms) |
|---|---|---|---|---|
| sem upstream (`meu_perfil` com token inválido; o adaptador responde sem ir à Petstore) | direto no adaptador | 200 | 2,5 | 3,6 |
| | via gateway | 200 | 80,6 | 105,8 |
| | **hop** | | **+78,2** | **+102,2** |
| com upstream (`resumo_da_loja`, 2 chamadas à Petstore) | direto | 30 | 301,7 | 427,1 |
| | via gateway | 30 | 388,3 | 433,5 |
| | hop | | +86,6 | +6,4 (ruído da Petstore) |

- O cenário sem upstream isola o custo do gateway: **~80 ms no p50 e ~100 ms no p95 por
  `tools/call`**.
- Não é reabertura de sessão com o upstream: contando as requisições no adaptador,
  10 `tools/call` via gateway geraram 12 POSTs em `/loja/mcp`. O custo está no próprio
  gateway (autenticação da key, resolução de permissões, logging).
- Para tools que já chamam APIs reais (centenas de ms), o hop pesa ~20-25%; para tools
  rápidas, domina. Não tentamos tunar (cache, workers, logging); isso fica como próximo
  passo.

## 7. Validação pelo Claude Code

`make claude-code` registrou o hub (`claude mcp add --transport http -s user agent-hub
http://localhost:4000/mcp/ --header ...`); `claude mcp get agent-hub` → `✔ Connected`.
Numa sessão nova não interativa (`claude -p ... --allowedTools "mcp__agent-hub__*"`,
rodando fora do repositório), o Claude Code listou exatamente as 5 tools da key
`claude-code` (sem `loja-criar_pedido`) e respondeu às perguntas do README: 72 pets
disponíveis, 1 vendido, e o nome do `user2` vazio no cadastro público (o registro da
Petstore hoje é `{"id":2,"username":"user2","userStatus":0}`).

## 8. Endurecimento depois do spike (limitações 1, 3 e 5 do README)

### 8.1 O LiteLLM tem opção nativa para algum dos dois problemas?

Busca no código instalado em `ghcr.io/berriai/litellm:v1.110.4`:

- **Anotações:** `proxy/mcp_server/openapi_to_mcp_generator.py` não preenche
  `annotations`, e nenhum arquivo do pacote cita `readOnlyHint` ou algum override de
  tool. Não há como anotar as tools de nível 0 por configuração.
- **Headers `x-mcp-*`:** `proxy/mcp_server/utils.py` e `mcp_server_manager.py` aceitam três
  formas, todas com precedência sobre o `auth_value` do servidor:
  `x-mcp-<servidor>-<header>`, `x-mcp-<access_group>-<header>` e o global obsoleto
  `x-mcp-auth`. Não achei configuração que desligue isso. Os headers de escopo
  `x-mcp-servers` e `x-mcp-access-groups` usam o mesmo prefixo.

### 8.2 Borda que remove `x-mcp-*` (ingress, Caddy 2.10.2)

`ingress/Caddyfile`: `reverse_proxy mcp-gateway:4000 { header_up -X-Mcp-* }`. O gateway
perdeu a porta publicada, e o ingress ficou com a 4000. Teste com a key `assistente`,
chamando `loja-meu_perfil` com cada header forjado (`Bearer forjado`):

| Header do cliente | Direto no gateway (de dentro do compose) | Pelo ingress |
|---|---|---|
| `x-mcp-loja-authorization` | **401**, com `http://domain-adapters:8000/loja/mcp` na mensagem | funciona normalmente |
| `X-MCP-LOJA-AUTHORIZATION` | **401** (mesma coisa) | funciona |
| `x-mcp-auth` (global) | **401** | funciona |
| `x-mcp-leitura_loja-authorization` (grupo) | **401** | funciona |
| `x_mcp_loja_authorization` (underscore) | funciona (o LiteLLM não reconhece) | funciona |

O `make smoke` repete as três primeiras pelo ingress.

**Latência da borda** (`make bench`, n=150 a 200, sem upstream): o hop do gateway medido
nesta máquina variou entre rodadas, de +93 a +138 ms no p50, e o acesso direto ao
adaptador variou de 2,3 a 4,3 ms. O ingress acrescentou de **-2 a +10 ms** no p50 sobre o
gateway, dentro do ruído. Um A/B com as keys `assistente` (3 grupos, 3 servidores) e `lucy`
(2 grupos, 2 servidores) deu +94,8 contra +92,5 ms, então o número de grupos não pesa.

### 8.3 Escrita isolada por estrutura (melhores práticas de privilégio mínimo)

Mudanças:
- **Adaptador:** `/loja/mcp`, só leitura e o prompt; `/loja_escrita/mcp`, só `criar_pedido`.
- **Gateway:** servidores `loja` e `loja_escrita`, com `allowed_tools` disjuntos.
- **Grupos por capacidade:** `leitura_catalogo`, `leitura_loja` e `escrita_loja`. O prefixo
  evita colisão com nomes de servidor, porque os dois aparecem em `/<nome>/mcp`. Incluir um
  consumidor agora não muda `config.yaml`.
- **Key:** grupos + `mcp_tool_permissions`, como defesa em profundidade.
- **Auditoria:** `scripts/auditar_keys.py` compara `/key/list` com o plano.

Testado no LiteLLM real, chamando `loja_escrita-criar_pedido` com o pet 276, que está
vendido. O adaptador recusa antes de gravar, então nenhum pedido foi criado:

| Key | `tools/list` em `/mcp/` | `loja_escrita-criar_pedido` | `loja-criar_pedido` |
|---|---|---|---|
| `assistente` (plano) | 6 tools, com `loja_escrita-criar_pedido` | chega ao adaptador ("pet 276 não está disponível (sold)") | "Tool 'criar_pedido' not found" |
| `lucy` (plano) | 5 tools, sem escrita | "User not allowed to call this tool." | "not found" |
| **feita à mão só com `[leitura_catalogo, leitura_loja]`**, sem `mcp_tool_permissions` | 5 tools, sem escrita | "User not allowed to call this tool." | "not found" |
| feita à mão só com `[escrita_loja]` | só `loja_escrita-criar_pedido` | chega ao adaptador | — |
| `lucy` em `/escrita_loja/mcp` ou `/loja_escrita/mcp` | **HTTP 403** "The key is not allowed to access the requested MCP servers" | — | — |

A terceira linha era o risco da seção 3, em que só o grupo dava todas as tools; agora a
key não alcança escrita. Uma key feita à mão com `mcp_servers: [loja_escrita]` ainda
alcançaria, porque o admin pode conceder servidores direto. Para isso existe a auditoria,
que a reprova ("fora do plano", e "servidores/toolsets concedidos direto" se o alias for
do plano), e o smoke testa isso.

### 8.4 Política de tools para o nível 0

O gerador emite `gateway/politica_de_tools.yaml` (nome prefixado → `leitura|escrita`).
O agente roda a tool direto só se alguma fonte, anotação ou política, disser leitura e
nenhuma disser escrita.

Com a Groq (`openai/gpt-oss-120b`), "Quantos pets estão vendidos?" antes parava pedindo
confirmação para `catalogo-consultar_estoque`. Agora:
1. o agente chamou `consultar_estoque`, que falhou com o 500 da Petstore;
2. chamou `listar_pets_por_status(sold)`;
3. respondeu "32".

"Compre 1 unidade do pet 276" continuou exigindo confirmação.

**Proposta de correção upstream, não aberta:** no gerador OpenAPI do LiteLLM, preencher
`readOnlyHint=true` e `idempotentHint=true` para GET/HEAD, e `idempotentHint=true` para
PUT/DELETE. Com isso, a política gerada pelo catálogo deixaria de ser necessária no nível 0.
