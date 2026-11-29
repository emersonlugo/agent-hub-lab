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
- [ ] Identidade via IdP real (JWT/JWKS)
- [ ] Idempotência persistente (Postgres)
- [ ] Investigar a latência do gateway
