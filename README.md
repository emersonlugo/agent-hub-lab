<p align="center">
  <a href="https://github.com/BerriAI/litellm">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/BerriAI/litellm/v1.110.4/ui/litellm-dashboard/public/assets/logos/litellm_logo_dark.png">
      <img alt="LiteLLM" src="https://raw.githubusercontent.com/BerriAI/litellm/v1.110.4/ui/litellm-dashboard/public/assets/logos/litellm_logo.png" width="340">
    </picture>
  </a>
</p>

<h1 align="center">Agent Hub Lab</h1>

<p align="center"><b>AI Gateway de MCP construído sobre o LiteLLM</b></p>

<p align="center">
  <a href="https://github.com/BerriAI/litellm"><img alt="Powered by LiteLLM v1.110.4" src="https://img.shields.io/badge/powered%20by-LiteLLM%20v1.110.4-1F23C4?style=for-the-badge"></a>
  <a href="https://modelcontextprotocol.io"><img alt="MCP Streamable HTTP" src="https://img.shields.io/badge/MCP-Streamable%20HTTP-111111?style=for-the-badge"></a>
  <a href="https://www.keycloak.org"><img alt="Keycloak 26.8.1" src="https://img.shields.io/badge/IdP-Keycloak%2026.8.1-4D4D4D?style=for-the-badge&logo=keycloak&logoColor=white"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker%20Compose-pronto-2496ED?style=for-the-badge&logo=docker&logoColor=white">
</p>

<p align="center">
  <img alt="AI Agent System → LiteLLM (AI Gateway · MCP) → MCP Tools (catalogo, loja, loja_escrita) → Domain Systems (Catálogo de pets, Loja)" src="docs/images/agent-hub-litellm.svg" width="100%">
</p>

Laboratório executável da proposta de **Agent Hub**. Os times de domínio publicam MCP
servers uma vez, e qualquer agente os consome por um **AI Gateway de MCP**: o
[LiteLLM](https://github.com/BerriAI/litellm) (`ghcr.io/berriai/litellm:v1.110.4`) numa
instância dedicada a MCP, separada do LiteLLM usado para modelos.

O laboratório prova, rodando de verdade:

1. **Nível 0 (declarativo):** um domínio vira MCP **sem escrever MCP server**. Uma spec
   OpenAPI pública e curada vira tools pelo próprio LiteLLM (`spec_path`).
2. **Nível 1 (adaptador):** o serviço `domain-adapters` cobre o que a spec não cobre:
   identidade do cliente vinda do JWT de um IdP real (Keycloak), composição de chamadas e
   escrita idempotente persistida em Postgres.
3. **Catálogo como fonte da verdade:** manifestos YAML de domínio e de consumidor são
   compilados para a config do gateway. Ninguém edita a config do gateway à mão.
4. **Uso real:** o gateway sobe com `docker compose`, e as tools funcionam no Claude Code.

Pesquisa, evidências do spike e números de latência estão em [`docs/FINDINGS.md`](docs/FINDINGS.md).

## Construído sobre o LiteLLM

O coração do hub é o LiteLLM. Este projeto não reimplementa gateway: ele usa o LiteLLM
como está, configurado só por arquivo gerado a partir de um catálogo, e acrescenta em volta
o que um hub corporativo precisa.

| O LiteLLM entrega (`mcp-gateway`) | Este projeto acrescenta em volta |
|---|---|
| Gateway MCP sobre Streamable HTTP, agregando vários servidores (`/mcp/` e `/<servidores>/mcp`) | **Catálogo como fonte da verdade:** manifestos YAML compilados para a config do LiteLLM, o plano de keys e a política de tools (`catalog_tools/`) |
| **OpenAPI → tools** sem escrever código (`spec_path`): é o nível 0 | **Lint da spec curada:** só GET, nomes de intenção, nenhum parâmetro de identidade |
| Virtual keys, access groups e `mcp_tool_permissions` por key | **Privilégio mínimo em camadas:** leitura e escrita em servidores e grupos separados, mais auditoria das keys (`make audit`) |
| Prefixo `<servidor>-<tool>` e repasse só dos headers permitidos (`extra_headers`) | **Adaptadores de nível 1:** identidade do cliente por JWT, composição de chamadas e escrita idempotente em Postgres |
| Credencial de serviço por servidor (`auth_value: os.environ/...`) | **Borda (Caddy)** que remove `x-mcp-*`, **IdP (Keycloak)** e integração com o **Claude Code** por `headersHelper` |
| Trilha de uso por key, em Postgres | Testes offline, de integração, smoke ponta a ponta e benchmark do gateway |

O que o LiteLLM faz, e onde ele surpreende (prefixos, permissões, headers, latência), está
medido em [`docs/FINDINGS.md`](docs/FINDINGS.md).

> Projeto independente, sem afiliação com a BerriAI nem endosso dela. LiteLLM e seu logo
> pertencem aos respectivos donos e aparecem aqui só para indicar a tecnologia sobre a qual
> o projeto foi construído. O logo do topo é carregado do repositório oficial, na tag
> v1.110.4. O ícone do trem no diagrama (`docs/images/agent-hub-litellm.svg`) foi recortado
> desse mesmo logo oficial; o restante do diagrama é original deste projeto.

## Arquitetura

### Os quatro termos

| Termo | O que é aqui |
|---|---|
| **Agente** | Um programa que usa um LLM para decidir quais ações tomar, em loop, até responder. Exemplos: `agent/assistente.py`, o Claude Code. |
| **MCP** (Model Context Protocol) | O protocolo aberto pelo qual o agente descobre e chama tools (`tools/list`, `tools/call`), lê prompts e resources. Aqui roda sobre Streamable HTTP. |
| **MCP server** | Quem **expõe** tools. Os servidores deste lab são o `catalogo` (gerado da OpenAPI pelo gateway) e o `loja` e o `loja_escrita` (leitura e escrita do domínio loja, no `domain-adapters`). O gateway também é um MCP server para os agentes. |
| **MCP client** | Quem **consome** tools, falando MCP com um server. O agente embute um MCP client; o gateway é MCP client dos servidores de domínio. |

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
                     │ permitidos                                                     │
                     └───────┬───────────────────────────────────────────┬────────────┘
           nível 0 (spec_path)│                                           │ nível 1 (url + token de serviço
                              ▼                                           ▼          + x-customer-token)
        Petstore pública (API REST)                      domain-adapters (Starlette, sem porta publicada)
        catalogo-listar_pets_por_status                  valida o JWT (RS256, iss, aud, exp) com o JWKS
        catalogo-buscar_pet_por_id                       /loja/mcp         → loja-resumo_da_loja
        catalogo-consultar_estoque                                           loja-meu_perfil
                                                         /loja_escrita/mcp → loja_escrita-criar_pedido
                                                              ├──► Petstore pública
                                                              └──► postgres, banco `adaptadores` (idempotência)

  catalog/*.yaml ──(catalog_tools/generate_gateway_config.py)──► gateway/config.yaml
                                                               + gateway/keys.plan.yaml ──► scripts/bootstrap_keys.py
                                                               + gateway/politica_de_tools.yaml ──► agentes
```

### Privilégio mínimo, em camadas

Leitura e escrita ficam separadas em todas as camadas, para que nenhuma configuração
isolada dê escrita a quem só tem leitura:

| Camada | Como separa |
|---|---|
| Adaptador | Endpoints diferentes: `/loja/mcp` só tem leitura; `/loja_escrita/mcp` só tem escrita. |
| Gateway: servidores | Cada domínio vira até dois servidores, `<dominio>` e `<dominio>_escrita`, cada um com o seu `allowed_tools`. |
| Gateway: access groups | Grupos são **capacidades** (`leitura_<dominio>`, `escrita_<dominio>`), não consumidores. Uma key só com grupos de leitura não enxerga escrita, mesmo sem `mcp_tool_permissions`. |
| Key | `mcp_tool_permissions` restringe tool a tool, por cima dos grupos. |
| Auditoria | `make audit` compara as keys do gateway com `keys.plan.yaml` e aponta key feita à mão, grupo ou tool a mais e servidor concedido direto. Roda no `make smoke`. |
| Borda | O ingress remove `x-mcp-*`, com que o cliente poderia sobrescrever a credencial que o gateway manda ao adaptador. |
| Agente | Escrita só com confirmação (anotação MCP + `politica_de_tools.yaml`). |

### Identidade do cliente (IdP)

| | Como é |
|---|---|
| Quem emite | Keycloak 26.8.1 (`keycloak` no compose), realm `agent-hub` importado de `identity/realm-agent-hub.json`. Senhas e segredos entram por placeholders `${...}` vindos do `.env`. |
| Login de pessoa | Cliente público `agent-hub-cli`, só **device flow** (RFC 8628) com PKCE S256: a pessoa digita a senha no IdP, nunca no terminal. Recebe um refresh token offline, guardado em `.keys/<perfil>.sessao.json` (0600, fora do git). |
| Automação (só lab) | Cliente confidencial `agent-hub-automacao`, só senha (ROPC), para smoke, bench e `LOGIN=senha`. |
| O token | Só o necessário: `iss`, `aud=agent-hub`, `sub`, `exp` e `cliente`. Não leva nome nem e-mail. O claim `cliente` (o usuário na Petstore) vem de um atributo que **só o admin** edita. |
| Validação | No adaptador (`domain_adapters/common/identity.py`): só RS256; `iss`, `aud`, `exp`, `iat` e `sub` obrigatórios; JWKS em cache, rebuscado quando a chave gira, com limite contra `kid` inventado. Falha fecha, e o motivo vai só para o log. |
| Validade | Access token de 1 h no cliente CLI, para caber numa sessão do Claude Code, e de 5 min no de automação. O `headersHelper` renova a cada conexão. |

### Idempotência

`criar_pedido` usa `IdempotenciaPostgres` (`domain_adapters/common/idempotency_pg.py`) no
banco `adaptadores`, que tem papel próprio e não alcança o banco do LiteLLM:
- a reserva é atômica (`INSERT ... ON CONFLICT DO NOTHING`); duas réplicas com a mesma
  chave chamam a origem uma vez só;
- o replay sobrevive ao reinício do adaptador;
- os registros valem 24 h, e uma reserva abandonada é retomada depois de 60 s;
- falha e cancelamento apagam a reserva.

`make test-integracao` prova esses casos contra o Postgres real.

### Níveis de integração de um domínio

| Nível | O time de domínio entrega | Quem escreve MCP | Quando usar |
|---|---|---|---|
| **0: declarativo** | Uma spec OpenAPI **curada**: só GET, `operationId` com nome de intenção, descrições para LLM e nenhum parâmetro de identidade. | Ninguém: o LiteLLM converte a spec (`spec_path`). | Dado público ou sem dono individual, onde uma chamada resolve. |
| **1: adaptador** | Uma pasta em `domain_adapters/<dominio>/` (monólito modular), hoje mantida pela plataforma de agentes. | O adaptador, com o SDK oficial de MCP. | Quando é preciso identidade do cliente, composição de chamadas, escrita idempotente ou corte de campos sensíveis. |
| **2: nativo** | O próprio MCP server do domínio, rodando no serviço do time. | O time de domínio. | Domínios maduros que querem controlar o contrato e o ciclo de vida. Para o hub, é um manifesto nível 1 apontando para a URL do time, com o mesmo token de serviço e as mesmas regras de identidade. **Não implementado neste lab.** |

O que vale nos três níveis: o catálogo declara dono, mantenedor, classificação de dados e
SLO; o consumidor só recebe o domínio com `approvedBy`; e a identidade do cliente vem
**sempre** do token, nunca de argumento de tool.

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
make test         # testes offline: Petstore e IdP falsos, rede externa bloqueada
make up           # gera a config e sobe postgres, keycloak, adaptadores, gateway e ingress
make keys         # cria as virtual keys dos consumidores em .keys/ (fora do git)
make smoke        # teste ponta a ponta contra o gateway e o IdP reais
make test-integracao  # idempotência contra o Postgres real
```

| Alvo | O que faz |
|---|---|
| `make install` | `uv sync` |
| `make lint` | lint da spec curada e checagem de que `gateway/` está em dia com `catalog/` |
| `make test` | `pytest`, totalmente offline (os casos de Postgres são pulados) |
| `make test-integracao` | `tests/test_idempotencia.py` contra o Postgres do compose, num esquema descartável |
| `make login` | login do cliente no IdP por device flow (`PERFIL=assistente` por padrão; `LOGIN=senha` só no lab) |
| `make generate` | compila `catalog/` para `gateway/config.yaml`, `gateway/keys.plan.yaml` e `gateway/politica_de_tools.yaml` |
| `make up` | `generate` + `docker compose up`, reiniciando o gateway para ele ler a config nova |
| `make keys` | `scripts/bootstrap_keys.py`: (re)cria uma key por consumidor |
| `make audit` | `scripts/auditar_keys.py`: keys do gateway vs `keys.plan.yaml`; falha se divergirem |
| `make smoke` | `scripts/smoke_test.py` |
| `make claude-code` | `scripts/setup_claude_code.sh` |
| `make bench` | latência `tools/call`: direto, gateway em `/mcp/`, gateway na rota com servidores e ingress, de dentro da rede do compose |
| `make down` | derruba o compose |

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

- "quais tools do agent-hub você enxerga?"
- "liste os pets disponíveis"
- "quantos pets estão vendidos?"
- "qual é o meu nome no cadastro?"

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
> guarda as sessões só em memória e o refresh token deixa de valer.

## Agente de exemplo

`agent/assistente.py` é um MCP client mais um loop com qualquer LLM compatível com OpenAI.
Preencha `LLM_BASE_URL`, `LLM_API_KEY` e `LLM_MODEL` no `.env` (validado com a Groq:
`https://api.groq.com/openai/v1` e `openai/gpt-oss-120b`) e rode:

```bash
.venv/bin/python -m agent.assistente "quantos pets estão vendidos?"
```

- **De quem é o dado:** o JWT vem de `AGENT_HUB_CUSTOMER_TOKEN`; senão, da sessão de
  `make login PERFIL=assistente`; senão, só no lab, do login por senha de `CUSTOMER_SUB`.
- **Rota:** conecta em `caminho_mcp` do consumidor (`/catalogo,loja,loja_escrita/mcp`).
- **Sem allow-list de nomes:** o agente usa o que `tools/list` devolve.
- **Política por anotação e catálogo:** a tool roda direto só se alguma fonte disser
  leitura e nenhuma disser escrita. As fontes são a anotação MCP (`read_only_hint`) e
  `gateway/politica_de_tools.yaml`, gerada do catálogo, que cobre o nível 0, cujas tools
  chegam sem anotação. Nos outros casos (escrita, fontes em desacordo, tool desconhecida),
  pede confirmação no terminal. Fora de um terminal, a resposta é sempre "não". Outro
  arquivo de política pode ser passado em `POLITICA_DE_TOOLS`.
- **Orçamento de passos:** `--max-passos`, padrão 6.
- **Proveniência:** número da resposta que não aparece em nenhum resultado de tool nem na
  pergunta vira `ALERTA`.

## Como adicionar um domínio

**Nível 0 (só spec):**
1. Copie da spec original apenas as operações GET úteis para
   `catalog/<dominio>/openapi.curated.yaml`. Use `operationId` em snake_case com intenção
   (ele vira o nome da tool), `description` de 60 caracteres ou mais dizendo quando usar e
   o que retorna, nenhum `summary` e nenhum parâmetro de pessoa ou conta. Cite a URL de
   origem em `info.description`.
2. Crie `catalog/domains/<dominio>.yaml` com `kind: McpServer`, `level: 0`,
   `upstream.baseUrl`, `upstream.openapi`, `identity: none`, `auth.type`, `description`,
   `dataClassification` e `slo`. Use `catalog/domains/catalogo.yaml` de modelo.
3. Rode `make lint && make generate && make up`.

**Nível 1 (adaptador):**
1. Crie `domain_adapters/<dominio>/server.py` com uma função que devolve o `MCPServer` de
   leitura e, se houver escrita, outra que devolve o de escrita, como em `loja/server.py`.
   Use `common/identity.py` para o cliente, `common/idempotency.py` para escritas e
   `common/upstream.py` para a API de origem. Anote cada tool com `ToolAnnotations`.
2. Registre os servidores no dicionário `dominios` de `domain_adapters/app.py`, com as chaves
   `<dominio>` e `<dominio>_escrita`. Isso monta `/<dominio>/mcp` e `/<dominio>_escrita/mcp`.
3. Crie `catalog/domains/<dominio>.yaml` com `level: 1`,
   `endpoint: http://domain-adapters:8000/<dominio>/mcp`,
   `writeEndpoint: http://domain-adapters:8000/<dominio>_escrita/mcp` (obrigatório se houver
   tool de escrita, e diferente de `endpoint`), `identity: customer-token-required`,
   `auth: {type: bearer_token, secretEnv: ADAPTERS_SERVICE_TOKEN}` e
   `tools: [{name, access: read|write}]`. O gerador cria os servidores `<dominio>` e
   `<dominio>_escrita` e os grupos `leitura_<dominio>` e `escrita_<dominio>`.
4. Escreva testes em `tests/` e rode `make test && make up`.

## Como adicionar um consumidor

1. Crie `catalog/consumers/<nome>.yaml` com `kind: Consumer` e
   `spec.domains: [{name, access: read|write, approvedBy}]`. Use `lucy.yaml` de modelo.
2. Rode `make generate`. Se faltar `approvedBy` ou o domínio não existir, o gerador falha
   com mensagem clara. Com `access: read`, o consumidor recebe só o grupo `leitura_<dominio>`;
   com `access: write`, também `escrita_<dominio>`.
3. Rode `make keys`, ou só a nova com `.venv/bin/python -m scripts.bootstrap_keys --only <nome>`.
   A key aparece em `.keys/<nome>.key`. Como os grupos são capacidades,
   incluir um consumidor **não muda** `gateway/config.yaml` nem exige reiniciar o gateway.
4. Configure o consumidor para usar `caminho_mcp` do plano (por exemplo,
   `/catalogo,loja/mcp`) em vez de `/mcp/`: as tools e as permissões são as mesmas, e cada
   chamada fica ~50 ms mais rápida.

## Estrutura

```
catalog/            manifestos (fonte da verdade) e a spec curada do nível 0
catalog_tools/      lint da spec (gate de CI) e gerador da config do gateway
gateway/            GERADO: config.yaml (LiteLLM), keys.plan.yaml e politica_de_tools.yaml; não edite
ingress/            Caddyfile da borda (remove headers x-mcp-* antes do gateway)
identity/           realm do Keycloak (clientes, mapeadores de claim, usuários de teste)
db/                 provisionamento idempotente do banco `adaptadores`
domain_adapters/    nível 1: app Starlette com um mount /<servidor>/mcp por servidor (leitura e escrita)
agent/              agente de exemplo e helper de conexão MCP com headers
scripts/            keys (bootstrap e auditoria), login no IdP e headersHelper, smoke, benchmark, setup do Claude Code
tests/              pytest offline (Petstore e IdP falsos) + integração com Postgres
docs/FINDINGS.md    pesquisa, respostas do spike com evidência e versões testadas
```

## Limitações encontradas

Todas estão medidas ou reproduzidas no container; os detalhes estão em `docs/FINDINGS.md`.

1. **Tools de nível 0 não têm `annotations`.** O LiteLLM v1.110.4 não anota tools geradas de
   OpenAPI (o gerador dele não tem esse campo, e não há configuração por tool).
   **Mitigado:** o catálogo gera `gateway/politica_de_tools.yaml`. Como o lint garante que o
   nível 0 é só GET, as tools dele saem como `leitura`, e o agente as roda sem confirmação.
   **Resta:** todo agente precisa ler esse arquivo, porque a informação não viaja no
   protocolo. A correção de verdade seria o LiteLLM preencher `readOnlyHint` em GET, uma
   proposta de PR registrada no FINDINGS e não aberta. O Claude Code usa o próprio sistema
   de permissões e não é afetado.
2. **`summary` vence `description`.** Na conversão de OpenAPI, o LiteLLM usa `summary` como
   descrição da tool. **Contorno:** o lint proíbe `summary` na spec curada.
3. **O LiteLLM deixa o cliente sobrescrever a credencial do servidor** com
   `x-mcp-<servidor>-authorization`, `x-mcp-<grupo>-authorization` ou o global `x-mcp-auth`.
   O efeito seria um 401 do adaptador, com a URL interna dele na mensagem de erro.
   **Mitigado:** o ingress (Caddy) é a única porta publicada e remove todo header `x-mcp-*`
   antes do gateway; o smoke prova isso. **Resta:** dentro da rede do compose, o gateway
   ainda é alcançável sem passar pela borda. Em produção, uma regra de rede deve permitir só
   ingress → gateway. Os headers `x-mcp-servers` e `x-mcp-access-groups` também caem; escolha
   servidores pelo caminho (`/<servidor>/mcp`).
4. **Latência do gateway.** A meta era no máximo +30 ms no p50 e **não foi atingida**.
   **Melhorado:** pela rota com os servidores na URL (`caminho_mcp`), o salto caiu de
   **+95 para +45 ms** no p50 e de +121 para +61 ms no p95. O agregador `/mcp/` custa ~50 ms
   a mais, com 1 ou 3 servidores na key. **Resta:** um piso de ~30 ms por requisição no
   LiteLLM (um `ping` MCP já custa isso; a autenticação da key sozinha, ~14 ms). As opções de
   configuração testadas (logs e atualização de gastos, nível de log, cache de keys) não
   mudam o p50. Sem um profiler dentro do gateway, não dá para atribuir o piso a funções;
   está tudo na seção 10 do FINDINGS. Para tools de centenas de ms, +45 ms é aceitável;
   para tools rápidas, pesa. O ingress acrescenta de 0 a 10 ms.
5. **Escrita isolada por estrutura.** O access group sozinho liberava todas as tools do
   servidor. **Resolvido:** a escrita fica em servidor, endpoint e grupo próprios, e uma key
   só com grupos de leitura não alcança escrita (tem teste no smoke). **Resta:** um admin
   ainda pode conceder `mcp_servers` ou o grupo de escrita direto numa key pela UI;
   `make audit` aponta isso. Nomes **com prefixo** em `mcp_tool_permissions` continuam zerando
   as tools do servidor sem erro; o gerador nunca os emite.
6. **Petstore pública é um sandbox compartilhado.** Os dados mudam a qualquer momento. Hoje
   `user1` não existe, `user2` está **sem nome** e `theUser` se chama John James. O usuário
   da Petstore de cada pessoa do IdP é o atributo `petstore_username` do realm; o padrão do
   lab é `theuser` → `theUser`. A Petstore responde **500**, e não 404, para usuário
   inexistente. Neste momento, o `/store/inventory` e as escritas dela também estão em 500.
   `criar_pedido` de verdade grava nesse sandbox público. Ele recusa pet inexistente ou que
   não esteja `available`, mas a checagem e a gravação não são atômicas: outro cliente pode
   vender o pet entre as duas chamadas, porque a Petstore não oferece reserva.
7. **Idempotência em Postgres.** **Resolvido:** é persistente e segura entre réplicas, e
   `make test-integracao` prova isso. **Resta:** retomar uma reserva abandonada (réplica que
   caiu no meio) repete a operação. No domínio loja isso é seguro, porque o id do pedido é
   determinístico por (cliente, chave) e a origem recebe o mesmo pedido de novo. Um domínio
   novo precisa de uma garantia equivalente na origem.
8. **IdP de laboratório.** **Resolvido:** o JWT do Keycloak, validado por JWKS, substituiu o
   token HMAC. **Resta:**
   - o Keycloak roda em modo dev, com dados no próprio container: recriá-lo derruba as
     sessões, e é preciso rodar `make claude-code` de novo;
   - o cliente `agent-hub-automacao` (senha, ROPC) existe só para automação do lab e não
     deve ir para produção;
   - em produção, o issuer seria o IdP da empresa, com TLS.
9. **O gateway só lê a config na partida.** `make up` reinicia o gateway depois de gerar.
10. **O prompt `loja-atendimento_loja` cita tools sem prefixo** (`meu_perfil`, `criar_pedido`);
    o agente as vê como `loja-meu_perfil` e `loja_escrita-criar_pedido`.
11. **O agente foi validado com um único LLM real** (Groq, `openai/gpt-oss-120b`). Ele prefere
    as tools de nível 0 para contar pets, que agora rodam sem confirmação. Em tools sem
    parâmetros, às vezes manda argumentos espúrios (`{"": {}}`), que o adaptador ignora.
    Quando ele **conta** itens de uma lista ("32 vendidos"), a checagem de proveniência gera
    falso positivo, porque o número não aparece literalmente no resultado.
12. **Mac Intel:** o `cryptography>=49` não publica wheel para macOS x86_64. O `pyproject.toml`
    restringe a versão `<49` só nessa plataforma.
13. **Token que vence no meio de uma sessão do Claude Code.** Quando o JWT do cliente expira,
    o adaptador responde com um erro de tool ("cliente não autenticado") dentro de um HTTP
    200, e não com 401. Por isso o Claude Code não roda o `headersHelper` de novo sozinho.
    **Contorno:** o access token do cliente CLI vale 1 h, e reconectar em `/mcp` (ou abrir
    uma sessão nova) busca outro.
14. **Listagens com servidor de nível 0 geram avisos.** Em operações como listar prompts e
    resources, o LiteLLM tenta abrir sessão MCP na URL da API REST do nível 0 (a Petstore), que
    responde "Not Found"; o resultado é um traceback de WARNING no log. As tools funcionam.
