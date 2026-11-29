# FINDINGS — pesquisa e spike

Data da pesquisa: 2026-11-29. Versões testadas:

| Componente | Versão |
|---|---|
| LiteLLM (imagem) | `ghcr.io/berriai/litellm:v1.110.4` |
| SDK MCP Python | `mcp==2.3.0` |
| Claude Code | 2.1.332 |
| Petstore v3 | spec `1.0.27`, OpenAPI `3.0.4` |
| jsonschema / jmespath (Tool Runtime) | `4.26.0` / `1.1.0` |
| ContextForge (spike) | `ghcr.io/ibm/mcp-context-forge:v1.1.1` |

> **Atualização (seção 12):** o nível 0 (`spec_path` do LiteLLM) foi trocado pelo Tool
> Runtime declarativo (`docs/TOOL_MANIFEST_SPEC.md`). As seções 1 a 11 ficam como histórico
> do spike; a seção 12 diz o que mudou e o que foi medido de novo.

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
- `headersHelper` (adotado na seção 11): é um comando que imprime um JSON de headers. O
  Claude Code roda o helper a cada conexão (no início da sessão e ao reconectar) e de novo
  depois de um 401/403 numa chamada de tool, com limite de 10 s. Os headers dinâmicos
  vencem os estáticos de mesmo nome. Num `.mcp.json` de projeto ou de escopo local, o helper
  só roda depois do diálogo de confiança da pasta.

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
- **Atualizado na seção 10:** com a rota que lista os servidores na URL, o hop cai para
  ~+45 ms.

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

## 9. Idempotência persistente (limitação 7 do README)

`IdempotenciaPostgres` (`domain_adapters/common/idempotency_pg.py`): uma linha por
`(cliente, chave)` com `impressao`, `estado` (`em_andamento` ou `concluido`), `resultado`
(jsonb) e `expira_em`. Cada passo é uma instrução atômica, em autocommit:
1. apaga a linha do escopo se ela venceu;
2. tenta reservar com `INSERT ... ON CONFLICT DO NOTHING`;
3. quem reservou executa a operação **fora** da conexão e grava `concluido`; se a
   operação falhar ou for cancelada, a reserva é apagada;
4. quem não reservou recebe conflito (argumentos diferentes), replay (`concluido`) ou
   `EmAndamento`, que chega ao agente como "tente de novo em instantes".

O banco `adaptadores` tem papel próprio, criado pelo serviço `db-init` (idempotente, roda
em todo `make up`), e esse papel não conecta no banco do LiteLLM. Conferido no Postgres:
`has_database_privilege('adaptadores', 'litellm', 'CONNECT') = f`.

`make test-integracao` roda `tests/test_idempotencia.py` na rede do compose, num esquema
descartável. **8 passaram:**
- o contrato comum às duas implementações (replay, conflito, escopo por cliente, falha
  não memorizada);
- a sobrevivência a um pool novo, que simula o restart;
- duas réplicas simultâneas, com origem chamada 1 vez, uma resposta de sucesso e um
  `EmAndamento`;
- a expiração e a retomada de reserva abandonada depois do prazo;
- o cancelamento liberando a reserva.

## 10. Investigação da latência (limitação 4 do README)

Meta adotada: hop do gateway de no máximo +30 ms no p50. Tudo medido dentro do compose,
sem upstream: `meu_perfil` com token inválido, e o adaptador responde em ~2,5 ms.

**Sem profiler.** A tentativa de rodar `py-spy` dentro do gateway, com `SYS_PTRACE` e o
binário baixado do PyPI (0.4.3, checksum conferido), foi bloqueada pela política de
permissões da sessão. A investigação seguiu por A/B de configuração e de forma da
requisição.

**Custo fixo do LiteLLM fora do MCP** (n=100):

| Rota | p50 (ms) |
|---|---|
| `GET /health/liveliness` (sem autenticação) | 1,4 |
| `GET /key/info` (autentica a key) | 15,2 |
| `GET /v1/mcp/server` (autentica + REST de MCP) | 28,5 |

**Opções de configuração** (A/B, uma por vez, mesma carga de 20 s, gateway recriado em
cada variante):

| Variante | p50 (ms) | p95 (ms) |
|---|---|---|
| base | 98,3 / 100,1 (repetida no fim) | 131,3 / 133,4 |
| `disable_spend_logs` + `disable_error_logs` | 94,2 | 117,6 |
| + `disable_spend_updates` | 95,6 | 118,2 |
| + `LITELLM_LOG=ERROR` | 95,5 | 118,4 |
| + `user_api_key_cache_ttl: 600` | 100,6 | 147,2 |

Nenhuma passa do ruído no p50. Desligar o registro de gastos tira ~13 ms do p95, mas
desligaria a trilha de uso por key, que é um requisito de governança do hub. Por isso não
adotamos.

**Forma da requisição** (n=60; keys temporárias, apagadas depois, com `make audit` OK):

| Requisição | p50 (ms) |
|---|---|
| `ping` em `/mcp/` | 62,9 |
| `ping` em `/loja/mcp` (piso por requisição) | 29,9 |
| `tools/list` em `/mcp/` (3 servidores) / em `/loja/mcp` | 128,8 / 81,7 |
| `tools/call` em `/mcp/`, com key de 1, 2 ou 3 servidores | 98,5 / 100,7 / 99,4 |
| `tools/call` em `/catalogo,loja/mcp`, mesma key | **46,9** |
| `tools/call` em `/loja/mcp`, mesma key | 47,6 |

O agregador `/mcp/` custa ~50 ms a mais **independentemente** de quantos servidores a key
enxerga. Com os servidores listados na URL, as tools, os prefixos e as permissões são os
mesmos (seção 6, item 5; o smoke confere). A latência cai pela metade.

**Decisão:** o plano de keys ganhou `caminho_mcp` por consumidor
(`/catalogo,loja/mcp`), e o Claude Code, o agente e o bench passaram a usá-lo. `make bench`
depois da mudança:

| Cenário | Caminho | p50 (ms) | p95 (ms) |
|---|---|---|---|
| sem upstream | direto | 2,4 | 3,2 |
| | gateway `/mcp/` | 98,0 | 124,6 |
| | **gateway pela rota** | **47,8** | **63,7** |
| | hop `/mcp/` / **hop rota** | +95,5 / **+45,4** | +121,4 / **+60,5** |
| com upstream (`resumo_da_loja`) | direto / `/mcp/` / rota | 151,6 / 260,7 / 202,5 | 181,8 / 328,3 / 213,3 |

**Meta não atingida:** sobram +45 ms, contra os +30 da meta. O piso de ~30 ms é o
`ping` na rota mais barata: autenticação da key (~14 ms) mais o transporte MCP do LiteLLM.
Nenhuma configuração o reduz. Próximos passos possíveis:
- perfil com `py-spy` (exige liberar `SYS_PTRACE` no container do gateway);
- abrir issue no LiteLLM sobre o custo do agregador `/mcp/`;
- para domínios em que 45 ms pesem, aceitar o custo ou medir se uma réplica do gateway
  mais perto do domínio compensa.

Expor o domínio sem o gateway não está entre as opções, porque perde a governança.

**Achado lateral:** em listagens de prompts e resources, o LiteLLM tenta sessão MCP na URL
REST do servidor de nível 0 (`https://petstore3.swagger.io/api/v3`) e registra
`MCP client run_with_session failed ... MCPError: Not Found` com traceback de WARNING. Não
afeta `tools/call`.

## 11. Identidade via IdP real (limitação 8 do README)

Keycloak 26.8.1 (`quay.io/keycloak/keycloak:26.8.1`; o 26.8.2 tinha 10 dias e ficou de
fora pela regra de versões com ao menos duas semanas). O realm vem de
`identity/realm-agent-hub.json`. Conferido no container:

| Premissa | Resultado |
|---|---|
| Placeholders `${VAR}` no import do realm | resolvidos do ambiente: as senhas e o segredo do `.env` funcionam |
| `KC_HOSTNAME=http://localhost:8180` + `KC_HOSTNAME_BACKCHANNEL_DYNAMIC` | `iss` = `http://localhost:8180/realms/agent-hub` tanto pedindo do host quanto de `keycloak:8080` dentro da rede; o JWKS vem pela rede interna |
| Claims do access token | só `aud=agent-hub`, `azp`, `cliente`, `exp`, `iat`, `iss`, `jti`, `scope`, `sid`, `sub`, `typ`: sem nome nem e-mail (`defaultClientScopes: [basic]`) |
| `cliente` vem de um atributo editável só pelo admin | `theuser` → `cliente=theUser`. O Keycloak põe o username em minúsculas, por isso o claim não usa `preferred_username` |
| Usuário sem o atributo | token sem `cliente`; o adaptador recusa |
| ROPC no cliente CLI | `400 unauthorized_client` (só device flow) |
| Device flow com PKCE | exige `code_challenge` (`S256`); sem ele, `400 Missing parameter: code_challenge_method` |
| Token offline | exigiu `realmRoles: [offline_access]` nos usuários importados; sem isso, `not_allowed: Offline tokens not allowed` |

**Device flow de ponta a ponta:** um navegador simulado abre a URL, envia usuário e
senha e aprova o consentimento. O resultado foi "Device Login Successful", a sessão em
`.keys/<perfil>.sessao.json` (0600) e um token `azp=agent-hub-cli` de 1 h com
`cliente=theUser`. A simulação gerencia os cookies à mão: o Keycloak os marca como
`Secure`, e o httpx não os envia por HTTP, embora um navegador os aceite em localhost.
Forçando a expiração do token em cache, `scripts.login --token` renovou com o refresh
token (`jti` novo) e manteve o refresh.

**Validação no adaptador:** `tests/test_identidade.py` tem 15 casos:
- recusados: token ausente, malformado, expirado, de outra audiência, de outro issuer,
  com assinatura forjada no mesmo `kid`, sem `cliente`, com `cliente` vazio, sem `sub`,
  com `alg=none` e com HS256 usando a chave pública como segredo;
- rotação de chave: rebusca o JWKS e recusa o token da chave antiga;
- 20 `kid` inventados geram 0 buscas extras ao JWKS;
- IdP fora do ar com cache: valida; sem cache: recusa.

No ambiente real, recriar o Keycloak gerou chaves novas, e o adaptador, com o JWKS
antigo em cache, passou a validar os tokens novos sem reinício (rotação real).

**Smoke** (14 verificações, todas OK):
- o JWT do Keycloak dá acesso ao perfil do `theUser`;
- um JWT forjado (mesmos claims e `kid`, outra chave) e um usuário do IdP sem cadastro na
  loja recebem o erro genérico;
- os motivos aparecem só no log do adaptador (`InvalidSignatureError` e
  `token sem o claim 'cliente'`).

**Claude Code** (`make claude-code`, device flow):
- o registro tem `headersHelper` e a rota `/catalogo,loja/mcp`;
- `~/.claude.json` não contém `x-litellm-api-key` nem `x-customer-token`;
- `claude mcp get` → `✔ Connected`;
- numa sessão nova (`claude -p`, fora do repositório), listou as 5 tools e respondeu
  "John James".

## 12. Tool Runtime declarativo (troca do nível 0)

Cada tool agora é um manifesto YAML (`catalog/domains/<dominio>/tools/*.yaml`) que descreve
uma chamada HTTP; o que não cabe em uma chamada vai para um `handler` Python. O serviço
`domain-adapters` virou o runtime: executa os manifestos e expõe `/<dominio>/mcp` e
`/<dominio>_escrita/mcp`. O LiteLLM continua como gateway, agora só com servidores por URL.
Especificação e decisões (D1 a D16): `docs/TOOL_MANIFEST_SPEC.md`.

### 12.1 Limitações do nível 0: o que foi resolvido

| Limitação do nível 0 (LiteLLM `spec_path`) | Agora | Como | Prova |
|---|---|---|---|
| Schema raso: `enum` e limites descartados | **resolvida** | o `input` do manifesto é publicado inteiro no `tools/list` (com `additionalProperties: false`) e validado com jsonschema 2020-12 | smoke: `enum` de `situacao` e `minimum/maximum` de `quantidade` **no schema que o gateway devolve**; Claude Code leu os mesmos valores |
| `summary` sobrepondo `description` | **resolvida** | só existe `description`, escrita para o LLM, com 60+ caracteres (regra 9) | lint |
| Tools sem anotações | **resolvida** | `access` vira `ToolAnnotations` (`read_only_hint`, `idempotent_hint`, `destructive_hint` em DELETE) | smoke e `tests/test_runtime.py` |
| Parâmetros de header não enviados | **resolvida** | `request.headers`, com `{secret.*}` só ali (regra 7) | `test_segredo_vai_so_no_header` |
| `0` e `false` sumindo da query | **resolvida** | placeholder ausente omite; `0`/`false` são enviados | `test_query_envia_zero_e_false_e_omite_ausentes` |
| Corpo de erro descartado | **resolvida** | `errors` por código ou faixa, `expose_upstream_message` (só a mensagem, cortada em 300 caracteres) e mensagens padrão | `test_mapeamento_de_erros` |
| Resposta sem recorte | **resolvida** | `pick` (JMESPath), `max_items` e `max_response_bytes`, com `truncated` e `omitidos` | `test_pick_e_max_items...`; o Claude Code relatou "deixou 7 de fora" |
| Identidade impossível de tirar do token | **resolvida** | `{token.<claim>}` só de token **verificado**; nome de identidade proibido no input (regra 4) | smoke: JWT forjado e usuário sem cadastro recebem "cliente não autenticado" |

O que **não** foi resolvido continua no README (limitações), por exemplo o hop de ~+50 ms
do gateway (seção 10).

### 12.2 O LiteLLM repassa o que o runtime publica

Conferido no compose (`ghcr.io/berriai/litellm:v1.110.4`, servidores por URL, rota
`/catalogo,loja,loja_escrita/mcp`):
- **schema:** `tools/list` traz o `inputSchema` completo (`enum`, `default`,
  `minimum`/`maximum`, `minLength`, `pattern`, `description` por campo, `additionalProperties`);
- **anotações:** chegam como o runtime gerou (`read_only_hint`, `destructive_hint`,
  `idempotent_hint`, `open_world_hint`);
- **resultado:** `structuredContent` e `isError` passam intactos;
- **erro de validação:** chega como texto:
  ``argumentos inválidos: `situacao` deve ser um de: available, pending, sold``.

### 12.3 Recarga a quente no ambiente real

`make reload` (`scripts/recarregar.py`) roda nesta ordem:
1. SIGHUP no runtime;
2. espera o `/healthz` registrar a recarga;
3. regenera `gateway/`;
4. `POST /key/update` de cada key, que mantém a mesma key e troca as permissões.

| Passo | Resultado |
|---|---|
| Manifesto novo `catalogo/listar_pets_reservados` | aplicado em ~1,8 s; o gateway **não reiniciou** (config igual) e o runtime também não (`StartedAt` igual); a key `lucy` já listou e chamou `catalogo-listar_pets_reservados` pelo gateway, e `make audit` deu OK |
| Manifesto inválido (`username` no input, URL fora da base, descrição curta) | recusado com as regras 4, 6 e 9 e a dica de cada uma; o runtime seguiu no catálogo anterior e a tool nova continuou respondendo |
| Manifestos removidos + `make reload` | volta ao catálogo do repositório |

Descobertas:
- o LiteLLM **não guarda em cache** o `tools/list` dos servidores por URL, e a tool nova
  apareceu na hora;
- o `POST /key/update` com `object_permission` atualiza as permissões de MCP sem trocar a key;
  o Claude Code e o agente não precisam de nada.

O `docker compose kill -s HUP` imprime "Killing/Killed", mas só manda o sinal.

### 12.4 Teste de contrato contra a Petstore pública

`make contract` (2026-11-29): **7/8 exemplos OK**.

| Tool | Exemplo | Resultado |
|---|---|---|
| `buscar_pet_por_id` | pet 10 / pet inexistente | OK / OK ("Pet não encontrado no catálogo.") |
| `listar_pets_disponiveis` | disponíveis / vendidos | OK / OK |
| `consultar_estoque` | estoque | **FALHOU**: `GET /store/inventory` responde **500 em 5 de 5 tentativas** hoje; a mensagem mapeada chegou certa |
| `criar_pedido` | pedido simples | OK |
| `meu_perfil` | `theUser` | OK ("John James") |
| `resumo_da_loja` | padrão | OK, com `estoque_por_situacao: null` e `aviso` (o handler tolera o 500 do estoque) |

A falha é do sandbox, não do runtime: o contrato existe para mostrar isso.

Outras descobertas da Petstore pública:
- `POST /store/order` sem `id` devolve **`id: 0`** em todo pedido, então `pedido_id` não
  identifica o pedido;
- os pets 1 a 5 sumiram (404); o 10 existe;
- `GET /user/<inexistente>` devolveu **500**, não 404 (visto no spike).

### 12.5 Latência (`make bench`, dentro do compose)

| Cenário | Tool | Direto no runtime p50 / p95 | Via gateway p50 / p95 | Hop p50 |
|---|---|---|---|---|
| sem upstream (passo 3 recusa) | `loja-meu_perfil` | 2,8 / 5,9 ms | 51,7 / 74,1 ms | **+48,9 ms** |
| sem upstream (passo 2 recusa) | `catalogo-listar_pets_disponiveis` | 3,2 / 3,9 ms | 57,8 / 141,4 ms | +54,6 ms |
| com upstream (1 chamada) | `catalogo-listar_pets_disponiveis` | 152,2 / 170,3 ms | 205,5 / 228,4 ms | +53,3 ms |
| com upstream (handler, 2 chamadas) | `loja-resumo_da_loja` | 299,7 / 305,0 ms | 349,3 / 430,5 ms | +49,6 ms |

O runtime custa ~3 ms por chamada sem rede, igual ao adaptador antigo; o hop do gateway
(~+50 ms) não mudou (seção 10). O ingress acrescenta de -9 a +5 ms, dentro do ruído.

### 12.6 Claude Code

Numa sessão nova do Claude Code (`claude -p`, fora do repositório, `make claude-code` com
`headersHelper`):
- **tools:** listou as 5 da key `claude-code`, sem escrita;
- **schema:** leu do schema `situacao` ∈ {available, pending, sold} (padrão `available`) e
  `limite` de 1 a 20 (padrão 5);
- **pets vendidos:** respondeu 27, avisando que a lista veio cortada em 20 (`omitidos: 7`);
- **cadastro:** respondeu "John James".

### 12.7 Build vs buy

O spike do IBM ContextForge v1.1.1 está em `docs/SPIKE_CONTEXTFORGE.md`. Ele atende
nativamente schema, anotações e permissões, mas não atende identidade do token nem
idempotência; erros e projeção atendem só em parte. Recomendação: manter o runtime próprio.
