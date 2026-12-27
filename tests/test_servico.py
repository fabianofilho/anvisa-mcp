"""Acesso do servidor do app: token curto, assinado, preso a este recurso."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from anvisa_mcp.config import Config
from anvisa_mcp.mcp_server.server import _app_http
from anvisa_mcp.mcp_server.servico import EMISSOR, TIPO, AcessoDeServico

RECURSO = "https://mcp.exemplo/anvisa/mcp"
CHAVE = Ed25519PrivateKey.generate()
PUBLICA = base64.urlsafe_b64encode(CHAVE.public_key().public_bytes_raw()).decode().rstrip("=")
PEDIDO = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def _token(chave: Any = CHAVE, tipo: str = TIPO, alg: str = "EdDSA", **troca: Any) -> str:
    agora = int(time.time())
    dados = {"iss": EMISSOR, "aud": RECURSO, "sub": "u1", "iat": agora, "exp": agora + 60} | troca
    dados = {k: v for k, v in dados.items() if v is not None}
    return jwt.encode(dados, chave, algorithm=alg, headers={"typ": tipo})


def _config(**campos: Any) -> Config:
    return Config(
        _env_file=None,
        transporte="streamable-http",
        mcp_login="supabase",
        mcp_login_recurso=RECURSO,
        supabase_anon_key="sb_publishable_teste",
        http_stateless=True,
        **campos,
    )


async def _chamar(config: Config, token: str | None) -> httpx.Response:
    app = _app_http(config)
    interno = app
    cabecalhos = {
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": "2025-06-18",
    }
    if token:
        cabecalhos["authorization"] = f"Bearer {token}"
    from anvisa_mcp.mcp_server.server import mcp

    async with mcp.session_manager.run():
        transporte = httpx.ASGITransport(app=interno)
        async with httpx.AsyncClient(transport=transporte, base_url="http://127.0.0.1:8000") as c:
            return await c.post(config.http_path, json=PEDIDO, headers=cabecalhos)


async def test_token_do_app_abre_as_ferramentas() -> None:
    r = await _chamar(_config(mcp_servico_chave_publica=PUBLICA), _token())
    assert r.status_code == 200, r.text
    assert "consultar_status_medicamento" in r.text


@pytest.mark.parametrize(
    "troca",
    [
        {"aud": "https://mcp.exemplo/outro/mcp"},
        {"iss": "https://outro"},
        {"exp": int(time.time()) - 60},
        {"exp": int(time.time()) + 3600},
        {"sub": None},
        {"sub": ""},
        {"iat": None},
        {"chave": Ed25519PrivateKey.generate()},
        # Assinar com a pública como se fosse segredo simétrico não pode valer.
        {"chave": PUBLICA * 2, "alg": "HS256"},
        {"chave": None, "alg": "none"},
    ],
)
async def test_token_que_nao_vale_e_recusado(troca: dict[str, Any]) -> None:
    r = await _chamar(_config(mcp_servico_chave_publica=PUBLICA), _token(**troca))
    assert r.status_code == 401
    assert "consultar_status_medicamento" not in r.text


async def test_outros_tokens_seguem_para_o_login() -> None:
    config = _config(mcp_servico_chave_publica=PUBLICA)
    for token in (None, "nada", _token(tipo="JWT")):
        r = await _chamar(config, token)
        assert r.status_code == 401
        assert "resource_metadata" in r.headers["www-authenticate"]


async def test_sem_chave_publica_o_token_do_app_nao_entra() -> None:
    assert (await _chamar(_config(), _token())).status_code == 401


def test_limite_por_pessoa_e_chave_torta() -> None:
    a = AcessoDeServico(chave_publica=PUBLICA, recurso=RECURSO, limite_por_usuario=1)
    assert a.conferir(_token()) == "u1"
    assert a._limitador.permitir("u1") and not a._limitador.permitir("u1")
    for ruim in ("curta", "ç" * 43, json.dumps({"k": 1})):
        with pytest.raises(ValueError):
            AcessoDeServico(chave_publica=ruim, recurso=RECURSO)
