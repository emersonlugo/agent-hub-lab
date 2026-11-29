"""Validação do JWT do cliente (offline, com IdP falso)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import jwt
import pytest

from domain_adapters.common.identity import IdentidadeInvalida, ValidadorDeToken

from .idp_falso import ISSUER, IdPFalso, nova_chave


@pytest.fixture
def idp() -> IdPFalso:
    return IdPFalso()


@pytest.fixture
async def validador(idp):
    v = ValidadorDeToken(idp.config, transport=idp.transporte(), intervalo_minimo=0)
    yield v
    await v.fechar()


@pytest.mark.anyio
async def test_token_valido_devolve_o_claim_cliente(idp, validador):
    assert await validador.validar(idp.emitir("theUser")) == "theUser"


def _forjar_hs256_com_a_chave_publica(idp: IdPFalso) -> str:
    # ataque clássico de confusão de algoritmo: HMAC usando a chave pública como segredo
    publica = json.dumps(idp.jwks()["keys"][0]).encode()
    cabecalho = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "kid": "chave-1", "typ": "JWT"}).encode())
    corpo = base64.urlsafe_b64encode(json.dumps({"cliente": "theUser", "iss": ISSUER, "aud": "agent-hub"}).encode())
    parte = cabecalho.rstrip(b"=") + b"." + corpo.rstrip(b"=")
    assinatura = base64.urlsafe_b64encode(hmac.new(publica, parte, hashlib.sha256).digest()).rstrip(b"=")
    return (parte + b"." + assinatura).decode()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "fabricar",
    [
        lambda idp: None,
        lambda idp: "nao-e-um-jwt",
        lambda idp: idp.emitir(ttl=-120),  # expirado (além da folga de 30 s)
        lambda idp: idp.emitir(aud="outro-servico"),
        lambda idp: idp.emitir(iss="http://idp-falso/realms/agent-hub"),
        lambda idp: idp.emitir(chave=nova_chave()),  # mesmo kid, chave de outra pessoa
        lambda idp: idp.emitir(cliente=None),  # usuário do IdP sem cadastro na loja
        lambda idp: idp.emitir(cliente=""),
        lambda idp: jwt.encode({"cliente": "theUser"}, key=None, algorithm="none"),
        _forjar_hs256_com_a_chave_publica,
    ],
    ids=[
        "ausente", "malformado", "expirado", "outra-audiencia", "outro-issuer",
        "assinatura-forjada", "sem-claim-cliente", "claim-vazio", "alg-none", "hs256-com-chave-publica",
    ],
)
async def test_tokens_invalidos_sao_recusados(idp, validador, fabricar):
    with pytest.raises(IdentidadeInvalida):
        await validador.validar(fabricar(idp))


@pytest.mark.anyio
async def test_claims_obrigatorios(idp, validador):
    sem_sub = jwt.encode(
        {"iss": ISSUER, "aud": "agent-hub", "cliente": "x", "iat": 1, "exp": 4_000_000_000},
        idp.chaves["chave-1"], algorithm="RS256", headers={"kid": "chave-1"},
    )
    with pytest.raises(IdentidadeInvalida):
        await validador.validar(sem_sub)


@pytest.mark.anyio
async def test_rotacao_de_chave_busca_o_jwks_de_novo(idp, validador):
    assert await validador.validar(idp.emitir("ana")) == "ana"
    antigo = idp.emitir("ana")
    idp.rotacionar()
    assert await validador.validar(idp.emitir("ana")) == "ana"  # kid novo: rebusca
    assert idp.buscas_de_jwks == 2
    with pytest.raises(IdentidadeInvalida):  # chave antiga saiu do JWKS
        await validador.validar(antigo)


@pytest.mark.anyio
async def test_kid_inventado_nao_vira_avalanche_no_idp(idp):
    validador = ValidadorDeToken(idp.config, transport=idp.transporte(), intervalo_minimo=60)
    await validador.validar(idp.emitir("ana"))
    for i in range(20):
        with pytest.raises(IdentidadeInvalida):
            await validador.validar(idp.emitir("ana", kid=f"inventado-{i}", chave=nova_chave()))
    assert idp.buscas_de_jwks == 1  # dentro do intervalo mínimo, nenhuma busca extra
    await validador.fechar()


@pytest.mark.anyio
async def test_idp_fora_do_ar_mantem_chaves_em_cache_e_fecha_sem_elas(idp):
    validador = ValidadorDeToken(idp.config, transport=idp.transporte(), ttl_jwks=0, intervalo_minimo=0)
    assert await validador.validar(idp.emitir("ana")) == "ana"
    idp.fora_do_ar = True
    assert await validador.validar(idp.emitir("ana")) == "ana"  # busca falhou, cache vale
    await validador.fechar()

    sem_cache = ValidadorDeToken(idp.config, transport=idp.transporte())
    with pytest.raises(IdentidadeInvalida):
        await sem_cache.validar(idp.emitir("ana"))
    await sem_cache.fechar()
