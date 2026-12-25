"""Widgets MCP App do anvisa-mcp: um HTML único por ferramenta, montado aqui.

O sandbox do host não deixa o cartão buscar nada fora dele, então o estilo, a marca e o
script (a ponte com o host incluída) entram dentro do próprio HTML. Não há etapa de build:
os arquivos desta pasta são montados na primeira leitura e guardados em memória.

Quem mostra o cartão é o cliente, e nem todo cliente desenha. Por isso cada ferramenta
continua devolvendo o texto completo: o cartão só repete o que a resposta já diz.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

MIME_WIDGET = "text/html;profile=mcp-app"
# Os hosts buscam o recurso a cada conversa: o teto é o mesmo dos outros conectores IA.med.
LIMITE_BYTES = int(2.5 * 1024 * 1024)

_PASTA = Path(__file__).parent


@dataclass(frozen=True)
class Widget:
    """Um cartão: o endereço ui:// do recurso e o script que o desenha."""

    uri: str
    titulo: str
    descricao: str
    script: str
    id_teste: str


REGISTRO = Widget(
    uri="ui://anvisa-mcp/registro",
    titulo="Registro de medicamento na Anvisa",
    descricao="Cartão com a situação, o número, a validade e o titular dos registros de "
    "consultar_status_medicamento (MCP App).",
    script="registro.js",
    id_teste="registro-medicamento",
)
SAMD = Widget(
    uri="ui://anvisa-mcp/samd",
    titulo="Dispositivos médicos de IA recentes na Anvisa",
    descricao="Lista de buscar_samd_recentes, com o veredito de IA marcado como "
    "heurístico (MCP App).",
    script="samd.js",
    id_teste="samd-recentes",
)


def _ler(nome: str) -> str:
    return (_PASTA / nome).read_text(encoding="utf-8")


@cache
def html_do_widget(widget: Widget) -> str:
    """O HTML inteiro do cartão, sem nada que o sandbox precise buscar."""
    estilo = _ler("comum.css").replace("</style", "<\\/style")
    codigo = "\n".join(_ler(nome) for nome in ("marca.js", "ponte.js", "avisos.js", widget.script))
    # O script entra dentro de <script>: o parser não pode ver o fechamento nem o comentário.
    codigo = codigo.replace("</script", "<\\/script").replace("<!--", "<\\!--")
    pagina = _ler("pagina.html")
    html = (
        pagina.replace("__TITULO__", widget.titulo)
        .replace("__ID__", widget.id_teste)
        .replace("/*__ESTILO__*/", estilo)
        .replace("/*__SCRIPT__*/", codigo)
    )
    if len(html.encode("utf-8")) > LIMITE_BYTES:
        raise ValueError(f"widget {widget.uri} passa do teto de {LIMITE_BYTES} bytes")
    return html
