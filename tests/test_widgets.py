"""Os dois cartões (MCP Apps): recurso ui://, ligação com a ferramenta e texto intacto."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from anvisa_mcp.mcp_server import server
from anvisa_mcp.mcp_server.capacidades import esconder_o_que_nao_existe
from anvisa_mcp.mcp_server.widgets import LIMITE_BYTES, MIME_WIDGET, REGISTRO, SAMD, html_do_widget

from .amostra_widgets import montar_base

CARTOES = {"consultar_status_medicamento": REGISTRO, "buscar_samd_recentes": SAMD}


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    caminho = montar_base(tmp_path)
    monkeypatch.setenv("DUCKDB_PATH", caminho)
    # Modo connector: o servidor não chama o LLM, só serve o que já foi classificado.
    monkeypatch.setenv("TRANSPORTE", "streamable-http")
    return caminho


@pytest.fixture(scope="module", autouse=True)
def _handshake_como_no_main() -> None:
    esconder_o_que_nao_existe(server.mcp)


@pytest.mark.parametrize("widget", [REGISTRO, SAMD])
def test_html_e_um_arquivo_so_sem_nada_de_fora(widget: Any) -> None:
    html = html_do_widget(widget)
    assert len(html.encode()) < LIMITE_BYTES
    assert "/*__" not in html and "__TITULO__" not in html, "sobrou marcador do montador"
    assert "Confira sempre na fonte oficial da Anvisa" in html
    # O sandbox não deixa buscar nada fora: nem script, nem estilo, nem imagem por endereço.
    assert not re.search(r"""(?:src|href)\s*=\s*["']https?:""", html)
    assert not re.search(r"<(?:script|link)[^>]+(?:src|href)\s*=", html)
    assert "data:image/png;base64," in html, "o símbolo da marca vai embutido"
    # O script não pode fechar a própria tag nem abrir comentário dentro do bloco.
    script = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    assert "</script" not in script.lower() and "<!--" not in script


def test_texto_do_cartao_so_entra_como_texto() -> None:
    """Nada do que o servidor manda pode virar HTML: sem innerHTML nem markup escrito."""
    for widget in (REGISTRO, SAMD):
        html = html_do_widget(widget)
        script = html.split("<script>", 1)[1]
        assert "innerHTML" not in script and "outerHTML" not in script
        assert "insertAdjacentHTML" not in script and "document.write" not in script


async def test_recursos_e_ferramentas_apontam_um_para_o_outro(base: str) -> None:
    async with Client(server.mcp) as cliente:
        recursos = {str(r.uri): r for r in (await cliente.list_resources()).resources}
        assert set(recursos) == {REGISTRO.uri, SAMD.uri}
        assert {r.mime_type for r in recursos.values()} == {MIME_WIDGET}
        ferramentas = {t.name: t for t in (await cliente.list_tools()).tools}
        for nome, widget in CARTOES.items():
            meta = ferramentas[nome].meta or {}
            assert meta["ui"]["resourceUri"] == widget.uri
            assert meta["ui/resourceUri"] == widget.uri
        leitura = await cliente.read_resource(REGISTRO.uri)
        conteudo = leitura.contents[0]
        assert conteudo.mime_type == MIME_WIDGET
        assert conteudo.text == html_do_widget(REGISTRO)


async def test_handshake_anuncia_recursos_mas_nao_prompts(base: str) -> None:
    async with Client(server.mcp) as cliente:
        capacidades = cliente.server_capabilities
        assert capacidades.resources is not None
        assert capacidades.prompts is None


async def test_ferramenta_continua_devolvendo_o_texto_completo(base: str) -> None:
    """Cliente que não desenha cartão (a tela do Claude Code no iPhone) lê só o texto."""
    async with Client(server.mcp) as cliente:
        resposta = await cliente.call_tool("consultar_status_medicamento", {"termo": "dipirona"})
        texto = resposta.content[0].text
        dado = json.loads(texto)
        assert dado == resposta.structured_content
        assert dado["total"] == 4 and dado["retornados"] == 4
        assert {r["numero_registro"] for r in dado["resultados"]} == {
            "1.0582.0010",
            "1.0582.0011",
            "1.0582.0012",
            "1.0582.0013",
        }

        resposta = await cliente.call_tool(
            "buscar_samd_recentes", {"dias": 90, "apenas_com_ia": False}
        )
        dado = json.loads(resposta.content[0].text)
        assert dado == resposta.structured_content
        origens = {r["numero_registro"]: r["classificacao"]["origem"] for r in dado["resultados"]}
        assert origens["8.3"] == "nao_classificado", (
            "o que não foi classificado vem como 'não se sabe'"
        )
