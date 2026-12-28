"""Entrypoint do servidor MCP (stdio por padrão, HTTP no modo connector).

Registra as duas tools. Nenhuma depende da outra ter rodado antes.
"""

from __future__ import annotations

import base64
import logging
import sys
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import Icon, ToolAnnotations
from pydantic import Field

from anvisa_mcp.config import Config, carregar_config
from anvisa_mcp.mcp_server.capacidades import esconder_o_que_nao_existe
from anvisa_mcp.mcp_server.limite import LimitadorPorOrigem, origem_da_requisicao
from anvisa_mcp.mcp_server.login import LoginSupabase
from anvisa_mcp.mcp_server.servico import AcessoDeServico
from anvisa_mcp.mcp_server.tools.medicamentos import (
    RespostaMedicamentos,
)
from anvisa_mcp.mcp_server.tools.medicamentos import (
    consultar_status_medicamento as _consultar_status_medicamento,
)
from anvisa_mcp.mcp_server.tools.samd import (
    RespostaSaMD,
)
from anvisa_mcp.mcp_server.tools.samd import (
    buscar_samd_recentes as _buscar_samd_recentes,
)
from anvisa_mcp.mcp_server.widgets import MIME_WIDGET, REGISTRO, SAMD, Widget, html_do_widget

logger = logging.getLogger(__name__)

# Ícone do servidor e das tools, no molde da família (ecg-mcp): o robô do IA.med
# com escudo do registro sanitário no visor. Em data URI, e não URL: o cliente precisa ver o
# ícone antes de autenticar, e o endereço do Funnel é um só para todos os servidores.
ICONE = [
    Icon(
        src="data:image/svg+xml;base64,"
        + base64.b64encode((Path(__file__).parent / "icone.svg").read_bytes()).decode(),
        mime_type="image/svg+xml",
        sizes=["any"],
    )
]

mcp = MCPServer("anvisa-mcp", version="0.1.0", icons=ICONE)


def _meta_do_cartao(widget: Widget) -> dict[str, Any]:
    """A ferramenta aponta para o cartão que a desenha (MCP Apps). A chave plana é a dos hosts
    que ainda não leem o objeto `ui`. Quem não desenha cartão ignora e usa o texto da resposta."""
    return {"ui": {"resourceUri": widget.uri}, "ui/resourceUri": widget.uri}


# As ferramentas só consultam a base local e não mudam nada. O diretório de conectores do
# Claude exige título e esta marca em toda ferramenta.
_SOMENTE_LEITURA = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


@mcp.resource(
    REGISTRO.uri,
    name="registro",
    title=REGISTRO.titulo,
    description=REGISTRO.descricao,
    mime_type=MIME_WIDGET,
)
def _cartao_registro() -> str:
    return html_do_widget(REGISTRO)


@mcp.resource(
    SAMD.uri,
    name="samd",
    title=SAMD.titulo,
    description=SAMD.descricao,
    mime_type=MIME_WIDGET,
)
def _cartao_samd() -> str:
    return html_do_widget(SAMD)


# Tetos dos parâmetros das tools. O connector e publico: sem teto, uma chamada
# com limite=100000 devolveu a base inteira (21 MB, 31.705 registros) e um
# cliente em laco vira gigabytes por minuto de resposta.
LIMITE_MAXIMO = 200
DIAS_MAXIMO = 3650


def _sem_exemplo[R: (RespostaMedicamentos, RespostaSaMD)](resposta: R, config: Config) -> R:
    """No serviço público, base indisponível é erro: registro fictício não sai daqui.

    O dado de exemplo serve a quem instala na própria máquina e ainda não sincronizou.
    """
    if config.modo_connector and resposta.fonte == "mock":
        raise ToolError(
            "A base da Anvisa não está disponível agora. Tente de novo em alguns minutos. "
            "Isto não diz nada sobre o que foi consultado."
        )
    return resposta


@mcp.tool(
    title="Registro de medicamento na Anvisa",
    annotations=_SOMENTE_LEITURA,
    icons=ICONE,
    meta=_meta_do_cartao(REGISTRO),
)
async def consultar_status_medicamento(
    termo: str,
    limite: Annotated[int, Field(ge=1, le=LIMITE_MAXIMO)] = 20,
) -> RespostaMedicamentos:
    """Consulta o status do registro de um medicamento na Anvisa.

    Busca por nome comercial, princípio ativo ou número de registro e devolve os
    registros que casam, com situação ('Ativo' ou 'Inativo', como o arquivo aberto
    da Anvisa publica), número de registro, data de vencimento do registro,
    empresa detentora e categoria.

    Aceita várias palavras em qualquer ordem (ex.: "amoxicilina clavulanato"), e a
    dose é ignorada, porque a base não traz dose.

    **Um princípio ativo comum tem centenas de registros**, um por detentor e
    apresentação: "dipirona" casa com 557. A resposta traz `total` (quantos casam
    na base inteira) e `retornados` (quantos vieram aqui). Com `truncado`
    True, os resultados são só uma parte, e o número que existe é o `total`.

    `coletado_em` diz quando a base foi atualizada pela última vez a partir do
    arquivo da Anvisa; acima de 48 horas a resposta traz aviso.

    Termo sem correspondência devolve lista vazia. Com a base indisponível, o
    serviço público devolve erro, que não diz nada sobre o medicamento.

    Args:
        termo: nome comercial ou princípio ativo (trecho, sem precisar de acento),
            ex.: "dipirona", ou número de registro, com ou sem pontos,
            ex.: "1.0582.0010". O número de 13 dígitos da apresentação também serve.
        limite: quantos registros trazer, de 1 a 200. Aumente para ver além dos
            primeiros.
    """
    config = carregar_config()
    resposta = await _consultar_status_medicamento(
        termo, caminho_db=str(config.duckdb_path), limite=limite
    )
    return _sem_exemplo(resposta, config)


@mcp.tool(
    title="Dispositivos médicos recentes na Anvisa",
    annotations=_SOMENTE_LEITURA,
    icons=ICONE,
    meta=_meta_do_cartao(SAMD),
)
async def buscar_samd_recentes(
    dias: Annotated[int, Field(ge=1, le=DIAS_MAXIMO)] = 90,
    apenas_com_ia: bool = True,
    apenas_software: bool = True,
    limite: Annotated[int, Field(ge=1, le=LIMITE_MAXIMO)] = 50,
) -> RespostaSaMD:
    """Lista dispositivos médicos Classe III/IV registrados recentemente na Anvisa.

    Cada registro traz uma classificação sobre uso de IA ou aprendizado de máquina.
    A Anvisa não publica esse campo: a classificação é automática, feita por um
    modelo de linguagem a partir do texto do registro, e cada item traz confiança,
    justificativa e `origem`. Ela não é fato regulatório.

    Registro ainda não classificado vem com origem='nao_classificado', que quer
    dizer "não se sabe", não "sem IA". `coletado_em` diz quando a base foi
    atualizada pela última vez.

    Args:
        dias: tamanho da janela, em dias, a contar de hoje (1 a 3650).
        apenas_com_ia: quando True, devolve só os classificados como usando IA.
        limite: quantos registros analisar nesta chamada (1 a 200), dos mais
            recentes para trás. Com `truncado=true` na resposta, sobraram registros
            no período que nem foram olhados: a contagem da lista não serve para
            dizer quantos existem.
        apenas_software: quando True, analisa só registros cujo texto sugere software.
            Com False, entram todos os dispositivos Classe III/IV do período, em geral
            sem classificação.
    """
    config = carregar_config()
    resposta = await _buscar_samd_recentes(
        dias=dias,
        apenas_com_ia=apenas_com_ia,
        apenas_software=apenas_software,
        limite=limite,
        caminho_db=str(config.duckdb_path),
        qwen_endpoint=config.qwen_endpoint,
        qwen_model=config.qwen_model,
        timeout_segundos=config.qwen_timeout_segundos,
        max_tentativas=config.qwen_max_tentativas,
        # No modo connector o servidor não chama o LLM: serve o cache.
        permitir_llm=not config.modo_connector,
        # Em nenhum modo o servidor escreve na base: quem grava e a CLI.
        gravar_cache=False,
    )
    return _sem_exemplo(resposta, config)


def _seguranca_de_transporte(config: Any) -> Any:
    """Regras de Host/Origin quando o servidor atende por um nome publico.

    O SDK so liga a protecao contra DNS rebinding sozinho quando o bind e
    loopback, e ai aceita apenas Host de loopback. Atrás de um tunel ou proxy o
    Host que chega e o nome publico, e a requisição legitima levaria 421. Em vez
    de desligar a checagem, declaramos os nomes por onde o servidor responde.

    Devolve None quando não ha nome publico configurado, deixando o padrao do
    SDK valer.
    """
    if not config.http_hosts_publicos:
        return None

    from mcp.server.transport_security import TransportSecuritySettings

    hosts: list[str] = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origens: list[str] = ["http://127.0.0.1:*", "http://localhost:*"]
    for nome in config.http_hosts_publicos:
        # Com e sem porta: atrás de TLS o Host costuma vir sem o ":443".
        hosts += [nome, f"{nome}:*"]
        origens += [f"https://{nome}", f"https://{nome}:*"]
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origens)


def _com_limite(app: Any, limite_por_minuto: int, limite_global: int) -> Any:
    """Embrulha o app ASGI com o teto de requisições por origem.

    O `run()` do SDK não aceita middleware, então o app e construido por
    `streamable_http_app()`, embrulhado aqui e servido por uvicorn.
    """
    limitador = LimitadorPorOrigem(limite_por_minuto, limite_global)

    async def middleware(scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await app(scope, receive, send)
            return
        origem = origem_da_requisicao(scope)
        if not limitador.permitir(origem):
            logger.warning("limite %s excedido (origem %s)", limitador.motivo_ultima_recusa, origem)
            await send(
                {
                    "type": "http.response.start",
                    "status": 429,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"retry-after", b"60"),
                    ],
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": b'{"erro":"limite de requisicoes excedido; tente em 1 minuto"}',
                }
            )
            return
        await app(scope, receive, send)

    return middleware


def _app_http(config: Config) -> Any:
    """App ASGI do modo connector: o MCP, o login (se ligado) e o limite por origem.

    O login fica por dentro do limite: quem estoura o teto da máquina é barrado
    antes de o servidor gastar uma leitura no Supabase.
    """
    app: Any = mcp.streamable_http_app(
        streamable_http_path=config.http_path,
        stateless_http=config.http_stateless,
        host=config.http_host,
        transport_security=_seguranca_de_transporte(config),
    )
    if config.mcp_login == "supabase":
        login = LoginSupabase(
            supabase_url=config.supabase_url,
            chave_anon=config.supabase_anon_key.get_secret_value(),
            recurso=config.mcp_login_recurso,
            caminho_mcp=config.http_path,
            plano_minimo=config.mcp_login_plano_minimo,
            limite_por_usuario=config.mcp_login_limite_por_usuario,
            emissores=config.mcp_login_emissores or None,
            auth_publica=config.mcp_login_auth_publica or None,
        )
        aberto, app = app, login.proteger(app)
        if config.mcp_servico_chave_publica:
            servico = AcessoDeServico(
                chave_publica=config.mcp_servico_chave_publica,
                recurso=config.mcp_login_recurso,
                limite_por_usuario=config.mcp_login_limite_por_usuario,
            )
            app = servico.proteger(aberto, app)
            logger.info("acesso do app ligado, recurso %s", config.mcp_login_recurso)
        logger.info(
            "login ligado: plano %s ou acima, recurso %s",
            config.mcp_login_plano_minimo,
            config.mcp_login_recurso,
        )
    return _com_limite(app, config.http_limite_por_minuto, config.http_limite_global_por_minuto)


def main() -> None:
    """Sobe o servidor MCP. Stdio por padrao; HTTP no modo connector."""
    config = carregar_config()
    # Este servidor tem tools e os dois cartoes (resources ui://). Prompts nao existem:
    # anunciar prompts faria quem mapeia o servidor gastar chamadas para descobrir lista vazia.
    esconder_o_que_nao_existe(mcp)
    logging.basicConfig(
        level=getattr(logging, config.log_level.upper(), logging.INFO),
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if config.transporte == "stdio":
        logger.info("anvisa-mcp subindo em stdio (LLM em %s)", config.qwen_endpoint)
        mcp.run(transport="stdio")
        return

    # Modo connector: somente leitura, sem LLM, e o sync roda fora deste
    # processo publicando a base por troca atomica.
    import uvicorn

    app = _app_http(config)
    logger.info(
        "anvisa-mcp em http://%s:%d%s (stateless=%s, sem LLM, limite %d/min por origem "
        "e %d/min global, base=%s)",
        config.http_host,
        config.http_porta,
        config.http_path,
        config.http_stateless,
        config.http_limite_por_minuto,
        config.http_limite_global_por_minuto,
        config.duckdb_path,
    )
    # Parada: sem este prazo o uvicorn espera as conexões SSE do claude.ai fecharem e o
    # serviço só saía no SIGKILL do systemd (90 s padrão, 15 s desde 25/10/2026).
    # Cinco segundos bastam para terminar a requisição em curso.
    uvicorn.run(
        app,
        host=config.http_host,
        port=config.http_porta,
        log_level="warning",
        timeout_graceful_shutdown=5,
    )
