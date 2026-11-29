# Spike build vs buy: IBM ContextForge

Data: 2026-11-29. Time-box: 2 h. Usado: ~1 h, dentro do limite.

## Escopo e versão

- **Imagem:** `ghcr.io/ibm/mcp-context-forge:v1.1.1`, de 2026-11-10.
  - A `v1.1.2`, de 2026-11-25, tinha 4 dias e ficou de fora pela regra das duas semanas.
  - A tag tem o prefixo `v`; `1.1.1` não existe no registry.
- **Como sobe:** perfil `spike` do compose, com SQLite em `/tmp` do container e porta `127.0.0.1:4444`.
  - Comando: `docker compose --profile spike up -d contextforge`.
  - Segredos `CF_JWT_SECRET_KEY` e `CF_ADMIN_PASSWORD` no `.env`.
  - Na partida, o ContextForge recusa segredos fracos. Ele exigiu `DEFAULT_USER_PASSWORD` com 12 caracteres ou mais.
- **O que foi registrado:** `listar_pets_disponiveis` e `meu_perfil` como tools REST, mais `criar_pedido` para testar escrita. As três ficaram num servidor virtual.
- **Como foi testado:** pelo endpoint MCP `/servers/<id>/mcp`, com o mesmo cliente MCP do lab.
- **Reprodução:** `scripts/spike_contextforge.py`, cuja saída é a evidência abaixo.
- **Também li o código instalado na imagem:**
  - `mcpgateway/services/tool_service.py` (`_substitute_url_template` e o ramo REST de `invoke_tool`);
  - `mcpgateway/schemas.py` (`ToolCreate`);
  - `plugins/jwt_claims_extraction`.

Token de teste: `python3 -m mcpgateway.utils.create_jwt_token --username admin@example.com --exp 240 [--admin] --secret "$JWT_SECRET_KEY"`, rodado dentro do container. O token de admin precisa de `--admin`; sem isso, o export devolve 403 "Admin privileges required".

## Requisitos

| # | Requisito | ContextForge v1.1.1 | Evidência |
|---|---|---|---|
| 1 | JSON Schema completo no `tools/list` | **Nativo** | O `input_schema` registrado volta inteiro no `tools/list`: `enum`, `default`, `minimum`/`maximum` e `additionalProperties: false`. A entrada é validada contra o schema (jsonschema) antes de chamar a API. |
| 2 | Identidade do token no path, sem argumento do LLM | **Não atende** (contorno em código) | A URL aceita `{param}`, mas `_substitute_url_template` só preenche a partir dos **argumentos da tool**. `meu_perfil` precisou de `username` no input: o LLM escolhe de quem é o cadastro (`{"username": "theUser"}` → "John James"). O plugin `jwt_claims_extraction` só copia os claims do token **do próprio ContextForge** para `global_context.state`, para plugins de autorização. Contorno: um plugin próprio de `tool_pre_invoke` que leia um claim verificado e injete o argumento, e um schema publicado sem o campo. É código Python dentro do ContextForge, e não foi testado no time-box. |
| 3 | Projeção e recorte da resposta | **Parcial** | Projeta com `jsonpath_filter` em jq: `[.[] \| {id, nome: .name, categoria: .category.name}] \| .[:20]`. Mas: o corte é silencioso (sem `truncated` nem contagem de omitidos); o resultado volta embrulhado numa lista (`[[...]]`) e só como texto, sem `structuredContent`; e o limite de tamanho é global (`rest_response_text_max_length`), não por tool. |
| 4 | Mensagens de erro legíveis | **Parcial** | Validação: `Invalid arguments for tool 'listar-pets-disponiveis': 'vendido' is not one of [...]`, seguido do dump do schema e da instância. A mensagem é legível, mas em inglês e verbosa. Erro da API: `HTTP 500: {"code":500,"message":"There was an error processing your request. It has been logged (ID: ...)"}`, ou seja, o **corpo do upstream** vai ao LLM. Não há mapeamento por código (equivalente ao 4.4), nem como esconder o corpo. |
| 5 | Anotações de leitura e escrita | **Nativo** (manual) | O campo `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`) chega no `tools/list`. Ele é escrito à mão por tool, não derivado do método. Os nomes viram kebab-case: `listar_pets_disponiveis` → `listar-pets-disponiveis`, e o `customName` guarda o original. |
| 6 | Idempotência em escrita | **Não atende** | Duas chamadas iguais de `criar-pedido` geraram dois `POST /store/order`, ambos com sucesso. Não há chave, replay nem conflito. O plugin `cached_tool_result` guarda resultados por argumentos, mas isso não é idempotência por chave nem escopada por cliente. |
| 7 | Configuração versionada em arquivo (GitOps) | **Contorno** | O estado vive no banco (SQLite ou Postgres) e é editável pela UI e pela API. Há export/import em JSON (`GET /v1/admin/export/configuration`, `POST /v1/admin/import/configuration`, com preview): dá para versionar o export e aplicar no CD. Mas não há um arquivo declarativo lido na partida, nem lint ou revisão por domínio, e mudanças pela UI geram drift. |
| 8 | Permissões por consumidor e por tool | **Nativo** | Servidores virtuais com o subconjunto de tools, teams/RBAC e tokens com escopo (`server_id`, `permissions`). Um token com escopo de outro servidor recebeu **HTTP 403** em `/servers/<id>/mcp`. |

Outros pontos observados:
- **Imagem:** 594 MB; a do LiteLLM tem 1,9 GB.
- **Recursos que o runtime próprio não tem:** UI de admin, métricas, rate limit por tool (`rate_limit`), circuit breaker e um catálogo grande de plugins (PII, OPA/Cedar, cache).
- **Sobreposição com o LiteLLM:** o ContextForge é ele mesmo um gateway, com auth, RBAC, servidores virtuais e logs. Adotá-lo só como "runtime de REST" atrás do LiteLLM dá dois planos de controle de consumidores e permissões. Adotá-lo no lugar do LiteLLM é outra decisão, fora do escopo deste spike.

## Recomendação: manter o runtime próprio

O ContextForge atende nativamente os requisitos 1, 5 e 8. Esses três já estão resolvidos aqui: o 1 e o 5 pelo runtime, o 8 pelo LiteLLM. Ele falha justamente nos requisitos que motivaram trocar o nível 0 do LiteLLM:
- **Identidade do token (2):** sem um plugin próprio, o LLM escolhe de quem é o dado. É o risco central do Agent Hub.
- **Idempotência (6):** escrita sem replay.
- **Erros (4):** o corpo do upstream chega ao LLM.
- **Projeção (3):** corte silencioso.

Contornar os quatro exige plugins Python dentro de um produto de terceiros, um código mais acoplado (às APIs internas de hooks de um produto de terceiros) do que o runtime inteiro, que tem ~1.200 linhas em `domain_adapters/runtime/` e é coberto por testes offline. E a configuração continuaria no banco, não no catálogo revisado por PR.

Quando revisitar:
- se a decisão passar a ser **trocar o LiteLLM** como gateway (RBAC, servidores virtuais e UI pesam a favor do ContextForge);
- ou se uma versão nova trouxer identidade por claim e idempotência nativas.

Ideias para trazer ao runtime, sem adotar o produto: um preview do import (diff do catálogo antes de aplicar) e rate limit por tool.
