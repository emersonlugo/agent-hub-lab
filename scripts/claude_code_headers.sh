#!/usr/bin/env bash
# headersHelper do Claude Code para o Agent Hub (registrado por `make claude-code`).
#
# O Claude Code roda este comando a cada conexão (e de novo após 401/403) e envia o
# JSON impresso como headers: a virtual key do consumidor e um JWT de cliente válido,
# renovado com o refresh token offline de .keys/<perfil>.sessao.json. Só o JSON vai
# para o stdout; erros vão para o stderr. O Claude Code desiste após 10 s.
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python -m scripts.login --perfil "${AGENT_HUB_PERFIL:-claude-code}" --headers
