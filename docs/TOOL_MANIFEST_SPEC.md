# Especificação do Manifesto de Tool (v1)

Este documento é o contrato do **Tool Runtime** do Agent Hub. Um manifesto
descreve **uma tool**: como validar a entrada, como montar **uma** chamada HTTP
para a API do domínio e como transformar a resposta. O runtime lê os manifestos
do catálogo e expõe cada domínio como um MCP server em `/<dominio>/mcp`, atrás
do gateway (LiteLLM).

## 1. Princípios

1. **Declarativo por padrão, código como exceção.** O manifesto resolve chamadas
   únicas com mapeamento de entrada e saída. O resto vai para um `handler` em
   código, registrado no mesmo catálogo e consumido do mesmo jeito.
2. **Uma chamada por manifesto.** Sem condicionais, loops, chamadas encadeadas ou
   expressões. Se precisar de lógica, use `handler`. Essa regra impede o YAML de
   virar uma linguagem de programação ruim.
3. **Identidade nunca vem do LLM.** O cliente vem do token verificado
   (`{token.sub}`) e nunca de um argumento da tool.
4. **Seguro por padrão.** Leitura é GET. Escrita exige confirmação e
   idempotência. Segredos só em headers. URL só para a base do próprio domínio.
5. **A OpenAPI é matéria-prima, não definição.** Ela gera o rascunho do
   manifesto (seção 8). O que roda é o manifesto curado.

### Não-objetivos

- Orquestrar várias chamadas, ter regra de negócio, transformar dados além de
  projeção e limites.
- Substituir o gateway: autenticação do consumidor, permissões por key e logs
  continuam no LiteLLM.

## 2. Estrutura do catálogo

```
catalog/
├─ domains/<dominio>/
│  ├─ domain.yaml          # kind: Domain (dono, base URL, identidade, SLO)
│  ├─ tools/<tool>.yaml    # kind: Tool, um arquivo por tool
│  └─ handlers.py          # opcional: tools em código (handler)
└─ consumers/<consumidor>.yaml   # kind: Consumer (sem mudança)
```

## 3. `domain.yaml`

```yaml
apiVersion: agenthub/v1
kind: Domain
metadata:
  name: credito                # nome do MCP server = prefixo das tools no gateway
  owner: time-credito          # dono dos dados e das regras (aprova PRs)
  maintainer: genai            # quem mantém os manifestos hoje
spec:
  description: Ofertas, simulação e situação de crédito do cliente
  baseUrlEnv: CREDIT_API       # única base permitida para as URLs das tools
  identity: customer-token-required   # ou: none
  defaults:
    timeout_ms: 3000
    max_response_bytes: 65536
  rateLimit: { rps: 20 }       # por domínio, no runtime
  dataClassification: confidencial
  slo: { availability: "99.9", p95LatencyMs: 800 }
```

## 4. `tools/<tool>.yaml`

### 4.1 Campos

| Campo | Obrigatório | Regra |
|---|---|---|
| `apiVersion`, `kind: Tool` | sim | `agenthub/v1` |
| `name` | sim | snake_case, `^[a-z][a-z0-9_]{2,63}$`, único no domínio |
| `description` | sim | 60 caracteres ou mais, escrita para o LLM: quando usar e o que retorna |
| `access` | sim | `read` ou `write`; vira `ToolAnnotations` (`read_only_hint`, `idempotent_hint`) |
| `input` | sim | JSON Schema (draft 2020-12), `type: object`; `additionalProperties: false` é aplicado sempre |
| `request` | um dos dois | chamada HTTP declarativa (4.2) |
| `handler` | um dos dois | `python:<modulo>.<funcao>` para tools em código |
| `response` | não | projeção e limites (4.3) |
| `errors` | não | mapeamento de erros (4.4) |
| `confirmation` | write: sim | `required`; proibido em `read` |
| `idempotency` | write: sim | 4.5 |
| `examples` | sim (1 ou mais) | entradas e expectativas para o teste de contrato (4.6) |

### 4.2 `request`

```yaml
request:
  method: GET                                    # read: só GET. write: POST, PUT, PATCH ou DELETE
  url: "{env.CREDIT_API}/customers/{token.sub}/offers"
  query:
    product: "{input.produto}"                   # omitido se o argumento não veio
    page: "{input.pagina}"                       # 0 e false SÃO enviados (diferente do LiteLLM)
  headers:
    x-api-key: "{secret.CREDIT_API_KEY}"
  body:                                          # só para write; objeto com placeholders
    amount: "{input.valor}"
  timeout_ms: 3000                               # sobrescreve o default do domínio
  retries: 1                                     # só para read; write nunca repete
```

**Placeholders**: substituição simples, sem expressões.

| Placeholder | Origem | Onde pode aparecer |
|---|---|---|
| `{input.<campo>}` | argumento validado da tool | path, query, body |
| `{token.sub}`, `{token.<claim>}` | token do cliente **verificado** | path, query, body |
| `{env.<VAR>}` | variável de ambiente do runtime | só no início da `url`, e tem de ser a `baseUrlEnv` do domínio |
| `{secret.<NOME>}` | cofre de segredos do runtime | **só** em `headers` |

**Regras de montagem:**
- Valores no path são URL-encoded e não podem conter `/`, `.` ou `..`.
- Um placeholder de `input` sem valor omite o parâmetro de query ou o campo do
  body. No path, gera erro de validação.
- No body, um placeholder que ocupa o valor inteiro preserva o tipo (número,
  booleano). Dentro de texto, vira string.

### 4.3 `response`

```yaml
response:
  pick: "offers[].{valor: amount, parcelas: maxInstallments, taxa: monthlyRate}"   # JMESPath
  max_items: 10            # corta listas depois do pick, e avisa no resultado
  empty_message: "Nenhuma oferta disponível no momento."
```

- Sem `pick`, a resposta volta inteira, respeitando `max_response_bytes`.
- O resultado MCP tem `structuredContent` (o JSON projetado) e um `TextContent`
  com o mesmo JSON serializado.
- Se houver corte, o resultado inclui `"truncated": true` e quantos itens foram
  omitidos.

### 4.4 `errors`

```yaml
errors:
  "404": "Cliente sem ofertas de crédito no momento."
  "422": expose_upstream_message      # repassa a mensagem da API (campo message/detail/error)
  "4xx": "Não foi possível consultar as ofertas com esses dados."
  "5xx": "O serviço de crédito está indisponível; tente mais tarde."
```

- A ordem de busca é: código exato → faixa (`4xx`/`5xx`) → padrão do runtime.
- `expose_upstream_message` devolve **só** a mensagem extraída, cortada em 300
  caracteres, nunca o corpo inteiro.
- Todo erro vira resultado de tool com `isError: true` e mensagem legível pelo
  LLM.

### 4.5 `idempotency` (obrigatório em write)

```yaml
idempotency:
  key_from: input.idempotency_key     # o input TEM de declarar esse campo (string, minLength 8)
  forward_header: Idempotency-Key     # opcional: também envia à API
```

O runtime guarda `(dominio, tool, token.sub, chave)` → resultado. Repetir com os
mesmos argumentos devolve o resultado anterior com `"replay": true`. Mesma chave
com argumentos diferentes é erro. O store é plugável: memória no lab,
Redis ou Postgres em produção.

### 4.6 `examples` (teste de contrato)

```yaml
examples:
  - name: cliente com ofertas
    customer: user1                   # sub do token emitido para o teste
    input: { produto: capital_giro }
    expect:
      status: ok                      # ok | error
      shape:                          # JSON Schema do resultado projetado
        type: array
        items: { required: [valor, parcelas] }
```

O CI roda os exemplos contra o staging do domínio (ou um fake) e falha se o
resultado não bater com `expect`.

## 5. Semântica de execução

Ordem fixa, igual para toda tool declarativa:

1. Recebe `tools/call` do gateway e valida o token de serviço.
2. Valida os argumentos contra o `input`. Se falhar, devolve erro legível, como
   "`produto` deve ser um de: capital_giro, antecipacao".
3. Se o manifesto usa `{token.*}`, verifica o token do cliente. Ausente ou
   inválido: erro "cliente não autenticado".
4. Em `write`, aplica a idempotência: se for replay, devolve o resultado salvo.
5. Monta a requisição (4.2) e chama a API com timeout. `retries` vale só em
   read e só para 5xx ou timeout.
6. Mapeia erros (4.4) ou aplica `response` (4.3).
7. Emite métricas e trace por domínio e por tool: latência, status, tamanho
   e truncamento.

## 6. Regras do lint (CI)

O CI falha quando:

1. o manifesto não segue o schema desta especificação;
2. `read` usa um método diferente de GET, ou declara `confirmation` ou `idempotency`;
3. `write` está sem `confirmation: required` ou sem `idempotency`;
4. `input` tem propriedade com nome de identidade (user, username, user_id,
   customer, customer_id, client, cliente, account, conta, cpf, cnpj, document,
   email, phone, merchant), em qualquer combinação de caixa ou separador;
5. o manifesto usa `{token.*}` mas o domínio tem `identity: none`;
6. a `url` não começa com `{env.<baseUrlEnv do domínio>}`;
7. aparece `{secret.*}` fora de `headers`;
8. aparece um `{input.x}` que não existe no `input`;
9. a descrição tem menos de 60 caracteres;
10. não há nenhum `examples`;
11. `request` e `handler` estão juntos, ou nenhum dos dois está presente;
12. o `pick` não compila como JMESPath.

## 7. Runtime

- **Um processo, vários domínios:** monta `/<dominio>/mcp` para cada pasta do
  catálogo.
- **Stateless:** escala horizontalmente. Só a idempotência usa um store
  externo.
- **Recarga a quente:** observa o catálogo (ou recebe um sinal do CD) e troca o
  registro de tools de forma atômica, sem derrubar conexões. Um manifesto
  inválido não entra; o anterior continua valendo.
- **Isolamento por domínio:** rate limit, timeout padrão e circuit breaker
  próprios.
- **Handlers:** `python:<modulo>.<funcao>` recebe `(input, ctx)`, em que `ctx`
  tem o cliente verificado, o client HTTP do domínio (com base URL, timeout e
  segredos) e o logger. A função devolve um dict ou lança `ToolError`.

## 8. Importação da OpenAPI

```
hub import-openapi --domain credito --spec <url|arquivo> --operation getOffers
```

Gera `catalog/domains/credito/tools/<nome>.yaml` em rascunho, com:
- `method` e `url`: path da spec com `{env.<baseUrlEnv>}`;
- `input`: o **schema completo** dos parâmetros e do body, resolvendo `$ref`;
- parâmetros de identidade já trocados por `{token.sub}`, com um comentário
  `# REVISAR`;
- `description` vazia e um `examples` de esqueleto.

O rascunho **não passa no lint** até ser curado, de propósito.

## 9. Exemplos completos (Petstore v3)

### Leitura com projeção

```yaml
apiVersion: agenthub/v1
kind: Tool
name: listar_pets_disponiveis
description: >
  Lista pets por situação de venda. Use quando o cliente perguntar quais pets
  estão disponíveis, reservados ou vendidos. Retorna id, nome e categoria.
access: read
input:
  type: object
  properties:
    situacao: { type: string, enum: [available, pending, sold], default: available }
request:
  method: GET
  url: "{env.PETSTORE_API}/pet/findByStatus"
  query: { status: "{input.situacao}" }
response:
  pick: "[].{id: id, nome: name, categoria: category.name}"
  max_items: 20
examples:
  - name: disponíveis
    input: { situacao: available }
    expect: { status: ok, shape: { type: array } }
```

### Leitura com identidade do token

```yaml
apiVersion: agenthub/v1
kind: Tool
name: meu_perfil
description: >
  Dados do cadastro do cliente autenticado (usuário, nome e situação da conta).
  Use quando o cliente perguntar sobre o próprio cadastro.
access: read
input: { type: object, properties: {} }
request:
  method: GET
  url: "{env.PETSTORE_API}/user/{token.sub}"
response:
  pick: "{usuario: username, nome: join(' ', [firstName || '', lastName || '']), situacao: userStatus}"
errors:
  "404": "Cadastro do cliente não encontrado."
examples:
  - name: cliente existente
    customer: user1
    input: {}
    expect: { status: ok, shape: { required: [usuario] } }
```

### Escrita idempotente

```yaml
apiVersion: agenthub/v1
kind: Tool
name: criar_pedido
description: >
  Cria um pedido de compra de um pet para o cliente autenticado. AÇÃO DE
  ESCRITA: só chame depois de o cliente confirmar pet e quantidade.
access: write
confirmation: required
input:
  type: object
  required: [pet_id, quantidade, idempotency_key]
  properties:
    pet_id: { type: integer, minimum: 1 }
    quantidade: { type: integer, minimum: 1, maximum: 10 }
    idempotency_key: { type: string, minLength: 8 }
idempotency:
  key_from: input.idempotency_key
request:
  method: POST
  url: "{env.PETSTORE_API}/store/order"
  body: { petId: "{input.pet_id}", quantity: "{input.quantidade}", status: placed, complete: false }
response:
  pick: "{pedido_id: id, pet_id: petId, quantidade: quantity, situacao: status}"
examples:
  - name: pedido simples
    customer: user1
    input: { pet_id: 1, quantidade: 1, idempotency_key: exemplo-0001 }
    expect: { status: ok, shape: { required: [pedido_id] } }
```

### Código: composição (`handler`)

```yaml
apiVersion: agenthub/v1
kind: Tool
name: resumo_da_loja
description: >
  Visão geral da loja: quantidade de pets por situação e exemplos disponíveis.
  Use para perguntas abertas como "como está a loja hoje?".
access: read
input:
  type: object
  properties:
    limite: { type: integer, minimum: 1, maximum: 20, default: 5 }
handler: python:loja.handlers.resumo_da_loja
examples:
  - name: padrão
    input: {}
    expect: { status: ok, shape: { required: [estoque_por_situacao] } }
```
