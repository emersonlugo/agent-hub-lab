"""IdP falso para testes offline: chaves RSA geradas no teste e JWKS via MockTransport."""

from __future__ import annotations

import json
import time
import uuid

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from domain_adapters.common.identity import ConfigDeIdentidade

ISSUER = "http://idp.teste/realms/agent-hub"
JWKS_URL = f"{ISSUER}/protocol/openid-connect/certs"


def nova_chave() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class IdPFalso:
    def __init__(self) -> None:
        self.chaves: dict[str, rsa.RSAPrivateKey] = {"chave-1": nova_chave()}
        self.buscas_de_jwks = 0
        self.fora_do_ar = False

    @property
    def config(self) -> ConfigDeIdentidade:
        return ConfigDeIdentidade(issuer=ISSUER, jwks_url=JWKS_URL)

    def rotacionar(self) -> str:
        kid = f"chave-{len(self.chaves) + 1}"
        self.chaves = {kid: nova_chave()}  # a antiga sai do JWKS
        return kid

    def jwks(self) -> dict:
        chaves = []
        for kid, privada in self.chaves.items():
            publica = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(privada.public_key()))
            chaves.append({**publica, "kid": kid, "use": "sig", "alg": "RS256"})
        return {"keys": chaves}

    def emitir(
        self,
        cliente: str | None = "user2",
        *,
        ttl: int = 300,
        kid: str | None = None,
        chave: rsa.RSAPrivateKey | None = None,
        **claims,
    ) -> str:
        kid = kid or next(iter(self.chaves))
        agora = int(time.time())
        dados = {"iss": ISSUER, "aud": "agent-hub", "sub": str(uuid.uuid4()), "iat": agora, "exp": agora + ttl}
        if cliente is not None:
            dados["cliente"] = cliente
        dados |= claims
        return jwt.encode(dados, chave or self.chaves[kid], algorithm="RS256", headers={"kid": kid})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) != JWKS_URL:
            return httpx.Response(404)
        self.buscas_de_jwks += 1
        if self.fora_do_ar:
            return httpx.Response(503)
        return httpx.Response(200, json=self.jwks())

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)
