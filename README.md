<h1 align="center">AI Gateway</h1>

<p align="center"><b>Lab de um AI Gateway de MCP construído sobre o LiteLLM</b></p>

<p align="center">
  <a href="https://github.com/BerriAI/litellm"><img alt="Powered by LiteLLM v1.110.4" src="https://img.shields.io/badge/powered%20by-LiteLLM%20v1.110.4-1F23C4?style=for-the-badge"></a>
  <a href="https://modelcontextprotocol.io"><img alt="MCP Streamable HTTP" src="https://img.shields.io/badge/MCP-Streamable%20HTTP-111111?style=for-the-badge"></a>
  <a href="https://www.keycloak.org"><img alt="Keycloak 26.8.1" src="https://img.shields.io/badge/IdP-Keycloak%2026.8.1-4D4D4D?style=for-the-badge&logo=keycloak&logoColor=white"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker%20Compose-pronto-2496ED?style=for-the-badge&logo=docker&logoColor=white">
</p>

<p align="center">
  <img alt="AI Agent System → LiteLLM (AI Gateway · MCP) → MCP Tools (catalogo, loja, loja_escrita) → Domain Systems (Catálogo de pets, Loja)" src="docs/images/agent-hub-litellm.png" width="100%">
</p>

Laboratório executável de um **AI Gateway de MCP**. Os times de domínio publicam MCP
servers uma vez, e qualquer agente os consome pelo gateway, numa instância dedicada a MCP,
separada da usada para modelos.

O laboratório prova, rodando de verdade:

1. **Tool Runtime declarativo:** cada tool é um manifesto YAML que descreve **uma**
   chamada HTTP (validação, identidade, montagem, erros, projeção). O código fica como
   válvula de escape (`handler`). Contrato: [`docs/TOOL_MANIFEST_SPEC.md`](docs/TOOL_MANIFEST_SPEC.md).
2. **Gateway LiteLLM:** autentica o consumidor, aplica as permissões por key e por tool e
   registra o uso. Ele aponta para o runtime por URL, sem `spec_path`.
3. **Catálogo como fonte da verdade:** manifestos de domínio, de tool e de consumidor
   passam por um lint de 12 regras e são compilados para a config do gateway. Ninguém
   edita a config do gateway à mão.
4. **Recarga a quente:** um manifesto novo aparece sem reiniciar nada, e um inválido é
   recusado sem derrubar o runtime (`make reload`).
5. **Uso real:** o gateway sobe com `docker compose`, e as tools funcionam no Claude Code
   com o schema completo.

Pesquisa, evidências e números de latência estão em [`docs/FINDINGS.md`](docs/FINDINGS.md).
O spike de build vs buy (IBM ContextForge) está em
[`docs/SPIKE_CONTEXTFORGE.md`](docs/SPIKE_CONTEXTFORGE.md).

## Construído sobre o LiteLLM

O gateway do hub é o LiteLLM. Este projeto não reimplementa gateway: usa o LiteLLM como
está, configurado só por arquivo gerado a partir de um catálogo, e acrescenta em volta o
que um hub corporativo precisa.

| O LiteLLM entrega (`mcp-gateway`) | Este projeto acrescenta em volta |
|---|---|
| Gateway MCP sobre Streamable HTTP, agregando vários servidores (`/mcp/` e `/<servidores>/mcp`) | **Catálogo como fonte da verdade:** manifestos YAML compilados para a config do LiteLLM, o plano de keys e a política de tools (`catalog_tools/`) |
| Servidores MCP por URL, com credencial de serviço (`auth_value: os.environ/...`) | **Tool Runtime declarativo** (`domain_adapters/runtime/`): schema completo, identidade do token, idempotência, erros mapeados, projeção e limites |
| Virtual keys, access groups e `mcp_tool_permissions` por key | **Privilégio mínimo em camadas:** leitura e escrita em servidores e grupos separados, mais auditoria das keys (`make audit`) |
| Prefixo `<servidor>-<tool>` e repasse só dos headers permitidos (`extra_headers`) | **Lint de 12 regras**, `hub import-openapi`, teste de contrato e recarga a quente |
| Trilha de uso por key, em Postgres | **Borda (Caddy)** que remove `x-mcp-*`, **IdP (Keycloak)** e integração com o **Claude Code** por `headersHelper` |

O que o LiteLLM faz, e onde ele surpreende (prefixos, permissões, headers, latência), está
medido em [`docs/FINDINGS.md`](docs/FINDINGS.md). Os limites do conversor OpenAPI dele
(nível 0) motivaram o runtime próprio: veja a seção 12.1 do FINDINGS.

> Projeto independente, sem afiliação com a BerriAI nem endosso dela. LiteLLM pertence aos
> respectivos donos e aparece aqui só para indicar a tecnologia sobre a qual o projeto foi
> construído.

## Arquitetura

### Os quatro termos

| Termo | O que é aqui |
|---|---|
| **Agente** | Um programa que usa um LLM para decidir quais ações tomar, em loop, até responder. Exemplos: `agent/assistente.py` e o Claude Code. |
| **MCP** (Model Context Protocol) | O protocolo aberto pelo qual o agente descobre e chama tools (`tools/list`, `tools/call`). Aqui roda sobre Streamable HTTP. |
| **MCP server** | Quem **expõe** tools. Os servidores deste lab estão no Tool Runtime: `catalogo` e `loja` (leitura) e `loja_escrita` (escrita). O gateway também é um MCP server para os agentes. |
| **MCP client** | Quem **consome** tools, falando MCP com um server. O agente embute um MCP client; o gateway é MCP client do runtime. |

### Fluxo

```
  Pessoa ──login (device flow, navegador)──► keycloak (IdP, localhost:8180) ──► JWT do cliente
                                                   │ JWKS (chave pública)
  Agente (Claude Code, assistente.py)              │      dois headers:
  └─ MCP client ──────────────────────────────┐    │      x-litellm-api-key  → quem chama (consumidor)
     (rota do consumidor: /catalogo,loja/mcp) │    │      x-customer-token   → de quem é o dado (JWT)
                                              ▼    │
                     ingress (Caddy, porta 4000) — remove headers x-mcp-*
                                              ▼    │
                     ┌──────────────── mcp-gateway (LiteLLM v1.110.4) ────────────────┐
                     │ autentica a key · grupos por capacidade + permissões por tool  │
                     │ prefixa as tools (<servidor>-<tool>) · repassa só os headers   │
                     │ permitidos (x-customer-token só para domínios com identidade)  │
                     └───────────────────────────┬────────────────────────────────────┘
                                                 │ url + token de serviço
                                                 ▼
          domain-adapters = Tool Runtime (Starlette + SDK MCP, stateless, sem porta publicada)
          executa catalog/domains/<dominio>/tools/*.yaml na ordem da seção 5 da especificação
          /catalogo/mcp      → catalogo-listar_pets_disponiveis, -buscar_pet_por_id, -consultar_estoque
          /loja/mcp          → loja-meu_perfil (declarativa), loja-resumo_da_loja (handler)
          /loja_escrita/mcp  → loja_escrita-criar_pedido (declarativa, idempotente)
               ├──► Petstore pública ({env.PETSTORE_API})
               ├──► keycloak (JWKS, para validar o JWT do cliente)
               └──► postgres, banco `adaptadores` (idempotência)

  catalog/ ──lint (12 regras)──► generate_gateway_config.py ──► gateway/config.yaml
                                                               + gateway/keys.plan.yaml ──► bootstrap_keys.py
                                                               + gateway/politica_de_tools.yaml ──► agentes
  catalog/ ──(montado no runtime; `make reload` = SIGHUP)──► registro de tools trocado sem reiniciar
```

### Uma tool declarativa

```yaml
# catalog/domains/loja/tools/meu_perfil.yaml
apiVersion: agenthub/v1
kind: Tool
name: meu_perfil
description: >
  Dados do cadastro do cliente autenticado (usuário, nome e situação da conta).
  Use quando o cliente perguntar sobre o próprio cadastro. ...
access: read                                        # vira readOnlyHint; leitura só com GET
input: { type: object, properties: {} }             # JSON Schema publicado inteiro no tools/list
request:
  method: GET
  url: "{env.PETSTORE_API}/user/{token.cliente}"    # o cliente vem do JWT verificado, nunca do LLM
response:
  pick: "{usuario: username, nome: join(' ', [firstName || '', lastName || '']), situacao: userStatus}"
errors:
  "404": "Cadastro do cliente não encontrado."
examples:
  - { name: cliente existente, customer: theUser, input: {}, expect: { status: ok, shape: { required: [usuario] } } }
```

Ordem de execução, igual para toda tool:
1. token de serviço do gateway;
2. argumentos contra o `input` (erro legível, como "`situacao` deve ser um de: available,
   pending, sold");
3. JWT do cliente, num domínio com identidade;
4. idempotência, em escrita;
5. montagem da requisição e chamada, com timeout, retries, circuit breaker e rate limit do
   domínio;
6. erros mapeados ou projeção;
7. métricas e log por domínio e tool.

### Privilégio mínimo, em camadas

Leitura e escrita ficam separadas em todas as camadas, para que nenhuma configuração
isolada dê escrita a quem só tem leitura:

| Camada | Como separa |
|---|---|
| Manifesto | `access: read` exige GET, sem confirmação nem idempotência; `access: write` exige `confirmation: required` e `idempotency` (lint, regras 2 e 3). |
| Runtime | Endpoints diferentes, derivados de `access`: `/loja/mcp` só tem leitura; `/loja_escrita/mcp` só tem escrita. |
| Gateway: servidores | Cada domínio vira até dois servidores, `<dominio>` e `<dominio>_escrita`, cada um apontando para o seu endpoint. |
| Gateway: access groups | Grupos são **capacidades** (`leitura_<dominio>`, `escrita_<dominio>`), não consumidores. Uma key só com grupos de leitura não enxerga escrita, mesmo sem `mcp_tool_permissions`. |
| Key | `mcp_tool_permissions` restringe tool a tool, por cima dos grupos. |
| Auditoria | `make audit` compara as keys do gateway com `keys.plan.yaml` e aponta key feita à mão, grupo ou tool a mais e servidor concedido direto. Roda no `make smoke`. |
| Borda | O ingress remove `x-mcp-*`, com que o cliente poderia sobrescrever a credencial que o gateway manda ao runtime. |
| Agente | Escrita só com confirmação (anotação MCP + `politica_de_tools.yaml`). |

### Identidade do cliente (IdP)

| | Como é |
|---|---|
| Quem emite | Keycloak 26.8.1 (`keycloak` no compose), realm `agent-hub` importado de `identity/realm-agent-hub.json`. Senhas e segredos entram por placeholders `${...}` vindos do `.env`. |
| Login de pessoa | Cliente público `agent-hub-cli`, só **device flow** (RFC 8628) com PKCE S256: a pessoa digita a senha no IdP, nunca no terminal. Recebe um refresh token offline, guardado em `.keys/<perfil>.sessao.json` (0600, fora do git). |
| Automação (só lab) | Cliente confidencial `agent-hub-automacao`, só senha (ROPC), para smoke, bench e `LOGIN=senha`. |
| O token | Só o necessário: `iss`, `aud=agent-hub`, `sub`, `exp` e `cliente`. Não leva nome nem e-mail. O claim `cliente` (o usuário na Petstore) vem de um atributo que **só o admin** edita; os manifestos o usam como `{token.cliente}` (decisão D1 da especificação). |
| Validação | No runtime (`domain_adapters/common/identity.py`): só RS256; `iss`, `aud`, `exp`, `iat` e `sub` obrigatórios; JWKS em cache, rebuscado quando a chave gira, com limite contra `kid` inventado. Num domínio `customer-token-required`, **toda** tool exige o token. Falha fecha com "cliente não autenticado", e o motivo vai só para o log. |
| Validade | Access token de 1 h no cliente CLI, para caber numa sessão do Claude Code, e de 5 min no de automação. O `headersHelper` renova a cada conexão. |

### Idempotência

Toda tool `write` declara `idempotency.key_from` (e o input, a chave). O runtime guarda
`(domínio, tool, sub do token, chave)` → resultado em `IdempotenciaPostgres`
(`domain_adapters/common/idempotency_pg.py`), no banco `adaptadores`, que tem papel próprio
e não alcança o banco do LiteLLM:
- a repetição com os mesmos argumentos devolve o resultado salvo com `"replay": true`, e a
  mesma chave com argumentos diferentes é erro;
- a reserva é atômica (`INSERT ... ON CONFLICT DO NOTHING`), então duas réplicas com a mesma
  chave chamam a API uma vez só;
- o replay sobrevive ao reinício do runtime;
- os registros valem 24 h, e uma reserva abandonada é retomada depois de 60 s;
- falha e cancelamento apagam a reserva: uma recusa da API não é memorizada.

`idempotency.forward_header` também manda a chave à API. `make test-integracao` prova o
store contra o Postgres real.

### Declarativo, código ou nativo

| Forma | O time entrega | Quando usar |
|---|---|---|
| **Tool declarativa** | Um `tools/<tool>.yaml` com `request`. | Uma chamada HTTP resolve: mapeamento de entrada, identidade do token, projeção e erros. É o padrão. |
| **Tool em código** | Um `tools/<tool>.yaml` com `handler: python:<dominio>.handlers.<funcao>` e a função em `handlers.py`. | Composição de chamadas, regra de negócio, transformação além de projeção. O handler recebe `(input, ctx)`: input validado, cliente verificado e o HTTP do domínio (só a base dele, com timeout, rate limit e circuit breaker). |
| **MCP server nativo** | O próprio MCP server do domínio, rodando no serviço do time. | Domínios maduros que querem controlar o contrato. Para o hub, é um servidor por URL no gateway, com o mesmo token de serviço e as mesmas regras de identidade. **Não implementado neste lab.** |

O que vale sempre: o catálogo declara dono, mantenedor, classificação de dados e SLO; o
consumidor só recebe o domínio com `approvedBy`; e a identidade do cliente vem **sempre**
do token, nunca de argumento de tool (regra 4 do lint).

## Pré-requisitos

- Docker com `docker compose`
- [`uv`](https://docs.astral.sh/uv/). Ele baixa o Python 3.12 se for preciso.
- Claude Code, para a seção de uso pelo Claude Code
- `gh`, só para publicar o repositório

## Começando

```bash
cp .env.example .env
# troque TODOS os valores "troque-..." por segredos aleatórios, por exemplo:
#   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
make install      # cria o .venv (Python 3.12) com as dependências travadas no uv.lock
make lint         # as 12 regras dos manifestos + gerados em dia
make test         # testes offline: Petstore, API e IdP falsos, rede externa bloqueada
make up           # gera a config e sobe postgres, keycloak, runtime, gateway e ingress
make keys         # cria as virtual keys dos consumidores em .keys/ (fora do git)
make smoke        # teste ponta a ponta contra o gateway e o IdP reais
make contract     # examples dos manifestos contra a Petstore pública
make test-integracao  # idempotência contra o Postgres real
```

| Alvo | O que faz |
|---|---|
| `make install` | `uv sync` |
| `make lint` | `catalog_tools/lint.py` (as 12 regras da seção 6) e checagem de que `gateway/` está em dia com `catalog/` |
| `make test` | `pytest`, totalmente offline (os casos de Postgres são pulados) |
| `make test-integracao` | `tests/test_idempotencia.py` contra o Postgres do compose, num esquema descartável |
| `make contract` | `scripts/contrato.py`: roda os `examples` de cada manifesto contra a Petstore pública e confere `status` e `shape` (rede; fora do `make test`) |
| `make login` | login do cliente no IdP por device flow (`PERFIL=assistente` por padrão; `LOGIN=senha` só no lab) |
| `make generate` | compila `catalog/` para `gateway/config.yaml`, `gateway/keys.plan.yaml` e `gateway/politica_de_tools.yaml` |
| `make up` | `generate` + `docker compose up`, reiniciando o gateway para ele ler a config nova |
| `make reload` | recarga a quente: SIGHUP no runtime; se aplicada, regenera `gateway/`, atualiza as permissões das keys e só reinicia o gateway se surgir um servidor novo |
| `make keys` | `scripts/bootstrap_keys.py`: (re)cria uma key por consumidor |
| `make audit` | `scripts/auditar_keys.py`: keys do gateway vs `keys.plan.yaml`; falha se divergirem |
| `make smoke` | `scripts/smoke_test.py` |
| `make claude-code` | `scripts/setup_claude_code.sh` |
| `make bench` | latência de `tools/call`: direto no runtime vs gateway vs ingress, de dentro da rede do compose |
| `make down` | derruba o compose |
| `./hub import-openapi` | rascunho de manifesto a partir de uma operação OpenAPI (ver abaixo) |

## Usando pelo Claude Code

Com o compose de pé (`make up`):

```bash
make claude-code
```

O script faz três coisas:
1. (re)cria a key do consumidor `claude-code`, com os grupos `leitura_catalogo` e
   `leitura_loja` e sem o servidor `loja_escrita`;
2. se ainda não há sessão que renove, faz o **login do cliente por device flow**. Ele mostra
   uma URL; abra no navegador e entre com um usuário do realm: `theuser` (Petstore
   `theUser`, nome John James) ou `user2`, com a senha `LAB_PASSWORD_*` do `.env`.
   Só no lab, `LOGIN=senha make claude-code` faz o login sem navegador, com a senha de
   `CUSTOMER_SUB`;
3. registra no Claude Code, com `claude mcp add-json -s user`, a rota do consumidor
   (`http://localhost:4000/catalogo,loja/mcp`) com
   `headersHelper: scripts/claude_code_headers.sh`. A cada conexão, o helper entrega a key
   e um JWT válido, renovado com o refresh token offline. **Nenhum dos dois fica gravado no
   `~/.claude.json`.**

Confira com `claude mcp get agent-hub`; o status deve ser `✔ Connected`. Depois **abra uma
sessão nova** do Claude Code, em qualquer pasta, e pergunte:

- "quais tools do agent-hub você enxerga?" (5, sem `criar_pedido`)
- "quais valores o argumento `situacao` de listar_pets_disponiveis aceita?" (o `enum`
  completo, lido do schema)
- "quantos pets estão vendidos?" (a resposta cita o corte: 20 itens, mais `omitidos`)
- "qual é o meu nome no cadastro?" (John James, sem pedir o usuário)
- "me mostre o pet 10"

Se preferir não gravar no escopo de usuário, existe a alternativa por projeto:
[`.mcp.json.example`](.mcp.json.example), que usa o mesmo `headersHelper`. Copie para
`.mcp.json` (está no `.gitignore`), rode `make login PERFIL=claude-code` e abra o Claude Code
na raiz do repositório. Num `.mcp.json` de projeto, o Claude Code só roda o helper depois que
você aceita o diálogo de confiança da pasta.

```bash
make login PERFIL=claude-code
cp .mcp.json.example .mcp.json && claude
```

Para remover: `claude mcp remove agent-hub -s user`.

> Rode `make claude-code` de novo depois de `make keys` ou `docker compose down -v`, que
> recriam ou apagam as keys. O helper lê a key do arquivo, então basta ela existir. Rode de
> novo também depois de recriar o container do `keycloak`, porque o IdP de laboratório
> guarda as sessões só em memória e o refresh token deixa de valer. O `make reload` não
> exige nada disso: ele atualiza as permissões sem trocar as keys.

## Agente de exemplo

`agent/assistente.py` é um MCP client mais um loop com qualquer LLM compatível com OpenAI.
Preencha `LLM_BASE_URL`, `LLM_API_KEY` e `LLM_MODEL` no `.env` (validado com a Groq:
`https://api.groq.com/openai/v1` e `openai/gpt-oss-120b`) e rode:

```bash
.venv/bin/python -m agent.assistente "quantos pets estão vendidos? e qual é o meu nome no cadastro?"
```

- **De quem é o dado:** o JWT vem de `AGENT_HUB_CUSTOMER_TOKEN`; senão, da sessão de
  `make login PERFIL=assistente`; senão, só no lab, do login por senha de `CUSTOMER_SUB`.
- **Rota:** conecta em `caminho_mcp` do consumidor (`/catalogo,loja,loja_escrita/mcp`).
- **Sem allow-list de nomes:** o agente usa o que `tools/list` devolve.
- **Política por anotação e catálogo:** a tool roda direto só se alguma fonte disser
  leitura e nenhuma disser escrita. As fontes são a anotação MCP (`read_only_hint`, que o
  runtime gera de `access`) e `gateway/politica_de_tools.yaml`, gerada do catálogo. Nos
  outros casos (escrita, fontes em desacordo, tool desconhecida), pede confirmação no
  terminal. Fora de um terminal, a resposta é sempre "não". Outro arquivo de política pode
  ser passado em `POLITICA_DE_TOOLS`.
- **Orçamento de passos:** `--max-passos`, padrão 6.
- **Proveniência:** número da resposta que não aparece em nenhum resultado de tool nem na
  pergunta vira `ALERTA`.

## Como adicionar uma tool declarativa

1. **Rascunho (opcional):** se a API tem OpenAPI, gere o ponto de partida:
   ```bash
   ./hub import-openapi --domain catalogo \
     --spec https://petstore3.swagger.io/api/v3/openapi.json --operation findPetsByTags
   ```
   O rascunho sai em `catalog/domains/catalogo/tools/find_pets_by_tags.yaml`, com o schema
   completo (`$ref` resolvido, `enum`, limites, `format`), identidade trocada por
   `{token.sub}` e cada ponto a revisar marcado com `# REVISAR`. **Ele não passa no lint até
   ser curado, de propósito.** `--name` escolhe o nome da tool, e `--out`, o arquivo.
2. **Cure o manifesto** (seção 4 da especificação):
   - `name` em snake_case, igual ao nome do arquivo;
   - `description` com 60+ caracteres, para o LLM: quando usar e o que retorna;
   - `access`;
   - `input` (JSON Schema), sem nenhum nome de identidade;
   - `request`, com a `url` começando em `{env.<baseUrlEnv do domínio>}`;
   - `response` (`pick`, `max_items`, `empty_message`);
   - `errors`;
   - ao menos um `examples`.

   Em escrita, inclua também `confirmation: required` e `idempotency`.
3. `make lint`. Cada problema diz o arquivo, a regra e como corrigir.
4. `make test`, e `make contract` para rodar os exemplos contra a API real.
5. Com o compose de pé, `make reload` (veja "Recarga a quente").

## Como adicionar uma tool em código

1. Escreva a função em `catalog/domains/<dominio>/handlers.py`:
   ```python
   from domain_adapters.runtime.handlers import ContextoDoHandler, ToolError

   async def minha_tool(input: dict, ctx: ContextoDoHandler) -> dict:
       dados = await ctx.http.get("/recurso", params={"q": input["q"]})  # só a base do domínio
       if not dados:
           raise ToolError("Nada encontrado para essa busca.")          # vira isError legível
       return {"total": len(dados), "cliente": ctx.cliente.claim("cliente") if ctx.cliente else None}
   ```
2. Crie o manifesto `tools/minha_tool.yaml` com `handler: python:<dominio>.handlers.minha_tool`
   no lugar de `request`. O resto é igual: `description`, `access`, `input`, `examples`
   e, se quiser, `response` e `errors`, que também valem para o handler. Modelo:
   `catalog/domains/loja/tools/resumo_da_loja.yaml`.
3. `make lint` confere com `ast`, sem importar, que a função existe no domínio. O runtime
   importa o módulo na recarga; um erro de import recusa o catálogo inteiro.

## Recarga a quente

O catálogo é montado no runtime (`./catalog:/app/catalog:ro`). Depois de editar:

```bash
make reload
```

1. O runtime recebe SIGHUP, refaz o lint e compila o catálogo novo (schemas, JMESPath,
   handlers, variáveis de ambiente) e só então troca o registro de tools, de forma atômica.
   Uma chamada em curso termina com o registro com que começou.
2. **Catálogo inválido:** a recarga é recusada, o `make reload` lista os problemas e sai
   com 1, e o registro anterior continua valendo. O `/healthz` do runtime mostra a última
   recarga, e o `/metrics` conta as aplicadas e as recusadas.
3. **Catálogo aplicado:** o script regenera `gateway/` e atualiza as permissões das keys
   (`POST /key/update`, mesma key). Uma tool nova num servidor existente não muda a config
   do gateway, então **nada reinicia**. Um servidor novo (domínio novo, ou a primeira
   escrita de um domínio) reinicia só o gateway.

O teste `tests/test_runtime.py::test_recarga_a_quente` prova os dois caminhos offline; a
demonstração no compose está na seção 12.3 do FINDINGS.

## Como adicionar um domínio

1. Crie `catalog/domains/<dominio>/domain.yaml` (`kind: Domain`), com:
   - `metadata.name` igual à pasta, mais `owner` e `maintainer`;
   - `description`;
   - `baseUrlEnv` (a variável com a base da API);
   - `identity` (`none` ou `customer-token-required`);
   - `defaults` (`timeout_ms`, `max_response_bytes`);
   - `rateLimit.rps`;
   - `dataClassification` e `slo`.

   Use `catalog/domains/loja/domain.yaml` de modelo.
2. Defina a variável `baseUrlEnv` no serviço `domain-adapters` do `docker-compose.yml`.
3. Adicione as tools (seções acima) e libere o domínio para os consumidores.
4. `make lint && make test && make up`. Domínio novo é servidor novo no gateway, que só lê
   a config na partida.

## Como adicionar um consumidor

1. Crie `catalog/consumers/<nome>.yaml` com `kind: Consumer` e
   `spec.domains: [{name, access: read|write, approvedBy}]`. Use `lucy.yaml` de modelo.
2. Rode `make generate`. Se faltar `approvedBy` ou o domínio não existir, o lint falha
   com mensagem clara. Com `access: read`, o consumidor recebe só o grupo `leitura_<dominio>`;
   com `access: write`, também `escrita_<dominio>`.
3. Rode `make keys`, ou só a nova com `.venv/bin/python -m scripts.bootstrap_keys --only <nome>`.
   A key aparece em `.keys/<nome>.key`. Como os grupos são capacidades, incluir um
   consumidor **não muda** `gateway/config.yaml` nem exige reiniciar o gateway.
4. Configure o consumidor para usar `caminho_mcp` do plano (por exemplo,
   `/catalogo,loja/mcp`) em vez de `/mcp/`: as tools e as permissões são as mesmas, e cada
   chamada fica ~50 ms mais rápida.

## Estrutura

```
catalog/            fonte da verdade: domains/<dominio>/{domain.yaml, tools/*.yaml, handlers.py} e consumers/
catalog_tools/      manifesto (schema e modelo), lint das 12 regras, gerador da config, hub import-openapi
hub                 CLI do catálogo (./hub import-openapi, ./hub lint)
gateway/            GERADO: config.yaml (LiteLLM), keys.plan.yaml e politica_de_tools.yaml; não edite
domain_adapters/    Tool Runtime: app Starlette (app.py) + runtime/ (registro, executor, servidor MCP)
                    + common/ (identidade JWT e idempotência)
ingress/            Caddyfile da borda (remove headers x-mcp-* antes do gateway)
identity/           realm do Keycloak (clientes, mapeadores de claim, usuários de teste)
db/                 provisionamento idempotente do banco `adaptadores`
agent/              agente de exemplo e helper de conexão MCP com headers
scripts/            keys (bootstrap, sincronização e auditoria), recarga, contrato, login no IdP e
                    headersHelper, smoke, benchmark, setup do Claude Code, spike do ContextForge
tests/              pytest offline (Petstore, API e IdP falsos) + integração com Postgres
docs/               TOOL_MANIFEST_SPEC.md (contrato + Decisões), FINDINGS.md, SPIKE_CONTEXTFORGE.md
```

## Limitações encontradas

Todas estão medidas ou reproduzidas no container; os detalhes estão em `docs/FINDINGS.md`.

1. **O LiteLLM deixa o cliente sobrescrever a credencial do servidor** com
   `x-mcp-<servidor>-authorization`, `x-mcp-<grupo>-authorization` ou o global `x-mcp-auth`.
   O efeito seria um 401 do runtime, com a URL interna dele na mensagem de erro.
   **Mitigado:** o ingress (Caddy) é a única porta publicada e remove todo header `x-mcp-*`
   antes do gateway; o smoke prova isso. **Resta:** dentro da rede do compose, o gateway
   ainda é alcançável sem passar pela borda. Em produção, uma regra de rede deve permitir só
   ingress → gateway. Os headers `x-mcp-servers` e `x-mcp-access-groups` também caem; escolha
   servidores pelo caminho (`/<servidor>/mcp`).
2. **Latência do gateway.** A meta de no máximo +30 ms no p50 **não foi atingida**.
   - **Medido:** com o runtime, o hop é de **~+50 ms** no p50 pela rota com os servidores na
     URL; o runtime sozinho custa ~3 ms.
   - **Por quê:** há um piso de ~30 ms por requisição no LiteLLM (seções 10 e 12.5 do
     FINDINGS). Para tools de centenas de ms isso é aceitável; para tools rápidas, pesa.
3. **Escrita isolada por estrutura.** O access group sozinho libera todas as tools do
   servidor, por isso a escrita fica em servidor, endpoint e grupo próprios (decisão D2).
   **Resta:** um admin ainda pode conceder `mcp_servers` ou o grupo de escrita direto numa
   key pela UI; `make audit` aponta isso. Nomes **com prefixo** em `mcp_tool_permissions`
   zeram as tools do servidor sem erro; o gerador nunca os emite.
4. **Petstore pública é um sandbox compartilhado.** Os dados mudam a qualquer momento.
   - **Usuários:** hoje `user1` não existe, `user2` está **sem nome** e `theUser` se chama
     John James. O usuário da Petstore de cada pessoa do IdP é o atributo
     `petstore_username` do realm; o padrão do lab é `theuser` → `theUser`.
   - **Estoque:** `/store/inventory` responde 500, e por isso o `make contract` tem 1 falha
     em 8 (seção 12.4 do FINDINGS); o `resumo_da_loja` tolera esse 500.
   - **Pedidos:** `criar_pedido` grava de verdade no sandbox público, e a Petstore devolve
     `id: 0` em todo pedido.
5. **`criar_pedido` declarativo perdeu duas garantias do adaptador antigo.**
   - **Disponibilidade:** a regra "só vende pet `available`" saiu, porque regra de negócio
     não cabe num manifesto. Se o domínio quiser essa regra, `criar_pedido` volta a ser
     handler.
   - **Id do pedido:** o id determinístico também saiu. Por isso, retomar uma reserva de
     idempotência abandonada (réplica que caiu no meio da chamada) pode gravar o pedido
     duas vezes. O manifesto manda a chave em `Idempotency-Key`, mas a Petstore ignora esse
     header. Uma API real deve deduplicar pela chave.
6. **Rate limit e circuit breaker em memória, por réplica.** Com N réplicas, o limite efetivo
   é N × `rps`, e cada réplica abre o circuito sozinha (decisão D15).
7. **Recarga de handler.** Um `handlers.py` alterado é importado de novo; os módulos antigos
   ficam em memória até o processo reiniciar. Estado global de módulo não é compartilhado
   entre versões.
8. **O gateway só lê a config na partida.** Só importa para servidor novo; o `make reload`
   reinicia o gateway nesse caso, e só nesse.
9. **IdP de laboratório.**
   - O Keycloak roda em modo dev, com dados no próprio container: recriá-lo derruba as
     sessões, e é preciso rodar `make claude-code` de novo.
   - O cliente `agent-hub-automacao` (senha, ROPC) existe só para a automação do lab e não
     deve ir para produção.
   - Em produção, o issuer seria o IdP da empresa, com TLS.
10. **O agente foi validado com um único LLM real** (Groq, `openai/gpt-oss-120b`). Quando ele
    **calcula** um número (20 itens + `omitidos: 7` = "27 vendidos"), a checagem de
    proveniência gera falso positivo, porque o número não aparece literalmente no resultado.
    Argumento espúrio agora é recusado com erro legível (`argumento desconhecido`), em vez de
    ignorado.
11. **Mac Intel:** o `cryptography>=49` não publica wheel para macOS x86_64. O `pyproject.toml`
    restringe a versão `<49` só nessa plataforma.
12. **Token que vence no meio de uma sessão do Claude Code.** Quando o JWT do cliente expira,
    o runtime responde com um erro de tool ("cliente não autenticado") dentro de um HTTP
    200, e não com 401. Por isso o Claude Code não roda o `headersHelper` de novo sozinho.
    **Contorno:** o access token do cliente CLI vale 1 h, e reconectar (ou abrir uma sessão
    nova) busca outro.
13. **Sem prompts nem resources.** A especificação só cobre tools; o prompt
    `atendimento_loja` do adaptador antigo saiu junto com ele.
14. **`make contract` depende de rede e do sandbox:** por isso fica fora do `make test` e
    pode oscilar sem mudança no código.
