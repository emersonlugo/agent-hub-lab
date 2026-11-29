# Lista de tarefas

- [x] 1. Esqueleto: git, pyproject (uv, Python 3.12), .gitignore, .env.example
- [x] 2. docs/FINDINGS.md com a pesquisa
- [x] 3. Catálogo + spec curada (nível 0) + lint + testes
- [x] 4. Gerador de config + keys.plan + testes
- [x] 5. domain-adapters (loja) + testes sobre HTTP real
- [x] 6. Docker Compose + bootstrap de keys + token de cliente + smoke test
- [x] 7. Spike no container (6 itens) + benchmark de latência
- [x] 8. Agente de exemplo + testes com LLM roteirizado
- [x] 9. Integração com Claude Code
- [x] 10. README
- [x] 11. Varredura de segredos + repositório privado no GitHub

## Endurecimento (pós-PoC)

- [x] Borda (Caddy) que remove headers `x-mcp-*`; gateway sem porta publicada
- [x] Escrita isolada: endpoint, servidor e access group próprios; grupos por capacidade
- [x] Auditoria de keys contra o plano (`make audit`, também no smoke)
- [x] Política de tools gerada do catálogo para o nível 0, usada pelo agente
- [x] Identidade via IdP real: Keycloak, device flow com PKCE, JWT validado por JWKS, headersHelper no Claude Code
- [x] Idempotência persistente em Postgres, segura entre réplicas (`make test-integracao`)
- [x] Latência investigada: rota com os servidores na URL (+95 -> +45 ms); meta de +30 ms não atingida (FINDINGS §10)

## Tool Runtime declarativo (branch `feat/tool-runtime`)

- [x] Especificação em `docs/TOOL_MANIFEST_SPEC.md`, com a seção "Decisões" (D1 a D16)
- [x] Catálogo em `catalog/domains/<dominio>/{domain.yaml, tools/*.yaml, handlers.py}`
- [x] Lint das 12 regras, com um teste por regra
- [x] Runtime: semântica da seção 5, anotações a partir de `access`, handlers, rate limit, circuit breaker, métricas e logs
- [x] Recarga a quente (`make reload`): manifesto novo sem reiniciar; inválido recusado (teste + demonstração no compose)
- [x] Gerador sem `spec_path` nem `allowed_tools`; `extra_headers` só com identidade
- [x] `hub import-openapi`, testado offline com a spec da Petstore 1.0.27
- [x] `make contract` contra a Petstore pública: 7/8 (estoque em 500 no sandbox)
- [x] Smoke com schema completo via gateway, erro legível, replay e `lucy`; bench runtime vs gateway
- [x] Claude Code numa sessão nova, com schema completo
- [x] Spike ContextForge (`docs/SPIKE_CONTEXTFORGE.md`): manter o runtime próprio
