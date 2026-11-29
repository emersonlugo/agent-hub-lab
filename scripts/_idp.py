"""Cliente OIDC do laboratório (Keycloak): login, renovação e sessões locais.

Dois clientes OAuth no realm `agent-hub` (identity/realm-agent-hub.json):
- agent-hub-cli: público, só device flow (RFC 8628) com PKCE. É o login de pessoa:
  abre o navegador, a pessoa digita usuário e senha no IdP, nunca no terminal.
- agent-hub-automacao: confidencial, só senha (ROPC). SÓ LABORATÓRIO: smoke, bench
  e scripts não interativos, com as senhas dos usuários de teste do .env.

A sessão (refresh token offline + último access token) fica em
.keys/<perfil>.sessao.json, com permissão 0600 e fora do git.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from scripts._comum import PASTA_KEYS

REALM = "agent-hub"
CLIENTE_CLI = "agent-hub-cli"
CLIENTE_AUTOMACAO = "agent-hub-automacao"
MARGEM_DE_RENOVACAO = 60  # segundos: renova antes de o access token vencer


class ErroDeLogin(Exception):
    pass


def idp_url() -> str:
    return os.environ.get("IDP_URL", "http://localhost:8180").rstrip("/")


def _endpoint(nome: str) -> str:
    return f"{idp_url()}/realms/{REALM}/protocol/openid-connect/{nome}"


def _credenciais(cliente_oauth: str) -> dict[str, str]:
    if cliente_oauth == CLIENTE_CLI:
        return {"client_id": CLIENTE_CLI}
    segredo = os.environ.get("KC_AUTOMACAO_CLIENT_SECRET")
    if not segredo:
        raise ErroDeLogin("defina KC_AUTOMACAO_CLIENT_SECRET no .env")
    return {"client_id": CLIENTE_AUTOMACAO, "client_secret": segredo}


def _pedir_token(dados: dict[str, str]) -> dict:
    resposta = httpx.post(_endpoint("token"), data=dados, timeout=10)
    corpo = resposta.json() if resposta.headers.get("content-type", "").startswith("application/json") else {}
    if resposta.status_code != 200:
        raise ErroDeLogin(f"IdP recusou ({resposta.status_code}): {corpo.get('error', '')} {corpo.get('error_description', '')}")
    return corpo


def senha_de_teste(usuario: str) -> str:
    variavel = "LAB_PASSWORD_" + usuario.upper().replace("-", "_")
    senha = os.environ.get(variavel)
    if not senha:
        raise ErroDeLogin(f"defina {variavel} no .env (senha do usuário de teste {usuario!r})")
    return senha


def token_por_senha(usuario: str, senha: str | None = None, *, offline: bool = False) -> dict:
    """SÓ LABORATÓRIO: ROPC no cliente de automação. Devolve a resposta do token endpoint."""
    return _pedir_token({
        "grant_type": "password",
        **_credenciais(CLIENTE_AUTOMACAO),
        "username": usuario,
        "password": senha or senha_de_teste(usuario),
        "scope": "openid offline_access" if offline else "openid",
    })


def login_por_dispositivo(avisar: Callable[[str], None] = lambda m: print(m, file=sys.stderr)) -> dict:
    """Device flow com PKCE: mostra a URL e espera a pessoa entrar no navegador."""
    verificador = secrets.token_urlsafe(64)
    desafio = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
    resposta = httpx.post(
        _endpoint("auth/device"),
        data={"client_id": CLIENTE_CLI, "scope": "openid offline_access", "code_challenge": desafio, "code_challenge_method": "S256"},
        timeout=10,
    )
    if resposta.status_code != 200:
        raise ErroDeLogin(f"IdP recusou o device flow ({resposta.status_code}): {resposta.text[:200]}")
    pedido = resposta.json()
    avisar(
        f"\nAbra no navegador e entre com o seu usuário do laboratório:\n  {pedido['verification_uri_complete']}\n"
        f"(ou {pedido['verification_uri']} com o código {pedido['user_code']}). Expira em {pedido['expires_in'] // 60} min.\n"
    )
    intervalo, limite = pedido.get("interval", 5), time.monotonic() + pedido["expires_in"]
    while time.monotonic() < limite:
        time.sleep(intervalo)
        try:
            return _pedir_token({
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": CLIENTE_CLI,
                "device_code": pedido["device_code"],
                "code_verifier": verificador,
            })
        except ErroDeLogin as exc:
            if "authorization_pending" in str(exc):
                continue
            if "slow_down" in str(exc):
                intervalo += 5
                continue
            raise
    raise ErroDeLogin("o código expirou antes do login; rode de novo")


def _arquivo(perfil: str) -> Path:
    return PASTA_KEYS / f"{perfil}.sessao.json"


def salvar_sessao(perfil: str, tokens: dict, cliente_oauth: str, refresh_anterior: str | None = None) -> None:
    PASTA_KEYS.mkdir(mode=0o700, exist_ok=True)
    sessao = {
        "cliente_oauth": cliente_oauth,
        "refresh_token": tokens.get("refresh_token") or refresh_anterior,
        "access_token": tokens["access_token"],
        "expira_em": int(time.time()) + int(tokens.get("expires_in", 60)),
    }
    temporario = _arquivo(perfil).with_suffix(".tmp")
    temporario.write_text(json.dumps(sessao), encoding="utf-8")
    temporario.chmod(0o600)
    temporario.replace(_arquivo(perfil))  # atômico: dois helpers simultâneos não corrompem o arquivo


def ler_sessao(perfil: str) -> dict | None:
    try:
        return json.loads(_arquivo(perfil).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def token_de_acesso(perfil: str, *, renovar: bool = False) -> str:
    """Access token válido do perfil: o do cache ou um renovado com o refresh token.

    `renovar=True` ignora o cache e vai ao IdP: é como se confirma que a sessão ainda vale
    (um IdP recriado tem chaves novas, e o token em cache, mesmo sem vencer, não vale mais).
    """
    sessao = ler_sessao(perfil)
    if not sessao or not sessao.get("refresh_token"):
        raise ErroDeLogin(f"perfil {perfil!r} sem sessão; rode `make login PERFIL={perfil}`")
    if not renovar and sessao["expira_em"] - MARGEM_DE_RENOVACAO > time.time():
        return sessao["access_token"]
    novos = _pedir_token({
        "grant_type": "refresh_token",
        **_credenciais(sessao["cliente_oauth"]),
        "refresh_token": sessao["refresh_token"],
    })
    salvar_sessao(perfil, novos, sessao["cliente_oauth"], refresh_anterior=sessao["refresh_token"])
    return novos["access_token"]
