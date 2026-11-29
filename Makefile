PY := .venv/bin/python

.PHONY: install lint test test-integracao contract generate up reload keys audit login smoke claude-code bench down env

install:
	uv sync

# as 12 regras do manifesto (docs/TOOL_MANIFEST_SPEC.md, seção 6) + gerados em dia
lint:
	$(PY) -m catalog_tools.lint
	$(PY) -m catalog_tools.generate_gateway_config --check

test:
	$(PY) -m pytest

# idempotência contra o Postgres do compose (precisa de `make up`)
test-integracao: env
	docker compose --profile testes run --rm --build testes-integracao

# examples dos manifestos contra a Petstore pública (rede; fora do `make test`)
contract:
	$(PY) -m scripts.contrato

generate:
	$(PY) -m catalog_tools.generate_gateway_config

env:
	@test -f .env || (echo "ERRO: crie o .env a partir do .env.example (cp .env.example .env) e troque os valores" && exit 1)

# O LiteLLM só lê a config na partida: depois de gerar, reinicia o gateway.
up: env generate
	docker compose up -d --build --wait
	docker compose restart mcp-gateway
	docker compose up -d --wait

# recarga a quente: o runtime relê o catálogo (SIGHUP); se aplicada, gateway e keys acompanham
reload: env
	$(PY) -m scripts.recarregar

keys: env
	$(PY) -m scripts.bootstrap_keys

# keys do gateway vs gateway/keys.plan.yaml (aponta keys feitas à mão)
audit: env
	$(PY) -m scripts.auditar_keys

# login do cliente no IdP (device flow); LOGIN=senha só no laboratório
login: env
	$(PY) -m scripts.login --perfil $(or $(PERFIL),assistente) --metodo $(or $(LOGIN),dispositivo)

smoke: env
	$(PY) -m scripts.smoke_test

claude-code: env
	./scripts/setup_claude_code.sh

# latência de tools/call direto no Tool Runtime vs via gateway, de dentro da rede do compose
bench: env
	set -a; . ./.env; set +a; docker compose run --rm --no-deps --build \
		-e GATEWAY_KEY="$$(cat .keys/assistente.key)" \
		-e IDP_URL=http://keycloak:8080 -e KC_AUTOMACAO_CLIENT_SECRET -e LAB_PASSWORD_THEUSER -e CUSTOMER_SUB \
		domain-adapters python -m scripts.bench_latencia

down:
	docker compose down
