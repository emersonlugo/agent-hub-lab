#!/usr/bin/env bash
# Registra o Agent Hub no Claude Code como servidor MCP HTTP, com headersHelper.
#
# 1. (re)cria a virtual key do consumidor `claude-code` (leitura em catalogo e loja);
# 2. faz login do cliente no IdP, se ainda não houver sessão que renove:
#    device flow no navegador (padrão) ou, SÓ NO LAB, LOGIN=senha com a senha do .env;
# 3. roda `claude mcp add-json` apontando para a rota do consumidor ($GATEWAY_URL/catalogo,loja/mcp) com
#    headersHelper = scripts/claude_code_headers.sh. Key e token NÃO ficam no
#    ~/.claude.json: o helper os entrega a cada conexão.
#
# Variáveis opcionais: MCP_NAME (padrão agent-hub), MCP_SCOPE (padrão user: vale em
# qualquer pasta), LOGIN (dispositivo|senha), CUSTOMER_SUB (usuário para LOGIN=senha).
set -euo pipefail

cd "$(dirname "$0")/.."
RAIZ="$(pwd)"
PY=.venv/bin/python
NOME="${MCP_NAME:-agent-hub}"
ESCOPO="${MCP_SCOPE:-user}"
HELPER="$RAIZ/scripts/claude_code_headers.sh"

command -v claude >/dev/null || { echo "ERRO: Claude Code (comando 'claude') não encontrado no PATH"; exit 1; }
[ -f .env ] || { echo "ERRO: crie o .env a partir do .env.example"; exit 1; }
set -a; . ./.env; set +a
GATEWAY="${GATEWAY_URL:-http://localhost:4000}"
curl -sf "$GATEWAY/health/liveliness" >/dev/null || { echo "ERRO: gateway fora do ar em $GATEWAY; rode 'make up'"; exit 1; }

$PY -m scripts.bootstrap_keys --only claude-code
$PY -m scripts.login --perfil claude-code --metodo "${LOGIN:-dispositivo}" --se-preciso
"$HELPER" >/dev/null || { echo "ERRO: o headersHelper falhou; veja a mensagem acima"; exit 1; }

# rota com os servidores do consumidor (caminho_mcp do plano): ~50 ms mais rápida que /mcp/
URL="$($PY -c 'from scripts._comum import url_mcp; print(url_mcp("claude-code"))')"
CONFIG="$($PY -c 'import json,sys; print(json.dumps({"type": "http", "url": sys.argv[1], "headersHelper": sys.argv[2]}))' "$URL" "$HELPER")"
claude mcp remove "$NOME" -s "$ESCOPO" >/dev/null 2>&1 || true
claude mcp add-json -s "$ESCOPO" "$NOME" "$CONFIG"

echo
echo "Pronto: servidor MCP '$NOME' registrado no escopo '$ESCOPO' com headersHelper ($HELPER)."
echo "Abra uma sessão nova do Claude Code e pergunte, por exemplo: \"qual é o meu nome no cadastro?\"."
echo "Para conferir: claude mcp get $NOME"
