"""Acesso do próprio app do IA.med, de servidor para servidor (IAM-64).

A checagem do plano Fellow consulta esta base pelo servidor do app, onde a pessoa já entrou
e já teve o plano conferido. Ali não há token OAuth de connector, e a sessão do navegador é
recusada aqui de propósito. Então o app assina um token curto com uma chave Ed25519 que só
ele tem, e este servidor confere com a chave pública, que não é segredo.

O token vale para um recurso só (`aud`) e por no máximo VIDA_MAXIMA segundos. Quem não traz
um token deste tipo segue para o login de sempre, sem mudança. Sem chave pública
configurada, este caminho não existe.

Este arquivo é idêntico no anvisa-mcp e no radar-cfm-mcp: mude em um, copie no outro.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .limite import LimitadorPorOrigem
from .login import _json, _token_do_cabecalho, usuario_atual

logger = logging.getLogger(__name__)

EMISSOR = "https://app.iamed.cc"
TIPO = "iamed-servico+jwt"
VIDA_MAXIMA = 120
FOLGA_SEGUNDOS = 10

AppAsgi = Callable[..., Awaitable[None]]


def ler_chave_publica(texto: str) -> Ed25519PublicKey:
    """A chave pública crua (32 bytes) em base64url. Levanta ValueError se não for."""
    bruto = base64.b64decode(texto + "=" * (-len(texto) % 4), altchars=b"-_", validate=True)
    return Ed25519PublicKey.from_public_bytes(bruto)


class AcessoDeServico:
    """Confere o token do app e deixa passar só quem o traz válido."""

    def __init__(self, *, chave_publica: str, recurso: str, limite_por_usuario: int = 60) -> None:
        self._chave = ler_chave_publica(chave_publica)
        self.recurso = recurso
        self._limitador = LimitadorPorOrigem(limite_por_usuario)

    @staticmethod
    def e_de_servico(token: str) -> bool:
        try:
            return jwt.get_unverified_header(token).get("typ") == TIPO
        except jwt.PyJWTError:
            return False

    def conferir(self, token: str) -> str | None:
        """O id de quem pediu, ou None se o token não vale."""
        try:
            dados = jwt.decode(
                token,
                self._chave,
                algorithms=["EdDSA"],
                audience=self.recurso,
                issuer=EMISSOR,
                leeway=FOLGA_SEGUNDOS,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.PyJWTError as erro:
            logger.warning("token de serviço recusado: %s", type(erro).__name__)
            return None
        if dados["exp"] - dados["iat"] > VIDA_MAXIMA or not dados["sub"]:
            logger.warning("token de serviço recusado: vida longa ou sem dono")
            return None
        return str(dados["sub"])

    def proteger(self, app: AppAsgi, com_login: AppAsgi) -> AppAsgi:
        """`app` é o MCP sem login; `com_login`, o mesmo MCP atrás do login de sempre."""

        async def middleware(scope: Any, receive: Any, send: Any) -> None:
            token = _token_do_cabecalho(scope) if scope.get("type") == "http" else None
            if token is None or not self.e_de_servico(token):
                await com_login(scope, receive, send)
                return
            usuario = self.conferir(token)
            if usuario is None:
                await _json(send, 401, {"erro": "token de serviço inválido"})
                return
            if not self._limitador.permitir(usuario):
                await _json(
                    send,
                    429,
                    {"erro": "limite de requisicoes excedido; tente em 1 minuto"},
                    [(b"retry-after", b"60")],
                )
                return
            marca = usuario_atual.set(usuario)
            try:
                await app(scope, receive, send)
            finally:
                usuario_atual.reset(marca)

        return middleware
