#!/usr/bin/env bash
# Registra o Agent Hub no Claude Code como servidor MCP HTTP.
#
# 1. (re)cria a virtual key do consumidor `claude-code` (leitura em catalogo e loja);
# 2. emite um token de cliente para $CUSTOMER_SUB (padrão user2), válido por 7 dias;
# 3. roda `claude mcp add --transport http` apontando para $GATEWAY_URL/mcp/ com os dois headers.
#
# Variáveis opcionais: MCP_NAME (padrão agent-hub), MCP_SCOPE (padrão user: vale em
# qualquer pasta), TOKEN_TTL (segundos).
set -euo pipefail

cd "$(dirname "$0")/.."
PY=.venv/bin/python
NOME="${MCP_NAME:-agent-hub}"
ESCOPO="${MCP_SCOPE:-user}"

command -v claude >/dev/null || { echo "ERRO: Claude Code (comando 'claude') não encontrado no PATH"; exit 1; }
[ -f .env ] || { echo "ERRO: crie o .env a partir do .env.example"; exit 1; }
set -a; . ./.env; set +a
GATEWAY="${GATEWAY_URL:-http://localhost:4000}"
curl -sf "$GATEWAY/health/liveliness" >/dev/null || { echo "ERRO: gateway fora do ar em $GATEWAY; rode 'make up'"; exit 1; }

$PY -m scripts.bootstrap_keys --only claude-code
KEY="$(cat .keys/claude-code.key)"
TOKEN="$($PY -m scripts.make_customer_token --sub "${CUSTOMER_SUB:-user2}" --ttl "${TOKEN_TTL:-604800}")"

claude mcp remove "$NOME" -s "$ESCOPO" >/dev/null 2>&1 || true
claude mcp add --transport http -s "$ESCOPO" "$NOME" "$GATEWAY/mcp/" \
  --header "x-litellm-api-key: Bearer $KEY" \
  --header "x-customer-token: $TOKEN"

echo
echo "Pronto: servidor MCP '$NOME' registrado no escopo '$ESCOPO' para o cliente ${CUSTOMER_SUB:-user2}."
echo "Abra uma sessão nova do Claude Code e pergunte, por exemplo: \"liste os pets disponíveis\"."
echo "Para conferir: claude mcp get $NOME"
