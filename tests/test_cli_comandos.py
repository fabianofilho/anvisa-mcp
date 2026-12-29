"""CLI: fontes, sync e os comandos que testam as tools fora do MCP."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
import respx
from typer.testing import CliRunner

import anvisa_mcp.cli as cli
from anvisa_mcp.config import Config
from anvisa_mcp.data.sources import DISPOSITIVOS_MEDICOS, FONTES, MEDICAMENTOS
from anvisa_mcp.data.sync import ResultadoSync, _gravar
from anvisa_mcp.store.db import conectar
from tests.test_cli import (
    ENDPOINT,
    _base_servida,
    _llm_no_ar,
    _vereditos,
    ambiente,
)

# O CliRunner só preserva estas sequências quando é chamado com color=True.
AMARELO = "\x1b[33m"
VERMELHO = "\x1b[31m"

_REMEDIO = {
    "numero_registro": "9",
    "nome_produto": "REMEDIO",
    "principio_ativo": None,
    "empresa_detentora": None,
    "situacao": "Ativo",
    "data_situacao": None,
    "categoria": None,
}


def _dispositivo(numero: str, nome: str, *, dias: int, descricao: str) -> dict[str, Any]:
    """Um dispositivo Classe III registrado há ``dias`` dias, no formato da tabela."""
    return {
        "numero_registro": numero,
        "nome_produto": nome,
        "empresa_detentora": "E",
        "classe_risco": "III",
        "situacao": "VIGENTE",
        "data_registro": date.today() - timedelta(days=dias),
        "descricao": descricao,
    }


def _consultar(caminho: Path, sql: str) -> list[tuple[object, ...]]:
    """Lê a base já fechada, como o connector lê."""
    conexao = duckdb.connect(str(caminho), read_only=True)
    try:
        return conexao.execute(sql).fetchall()
    finally:
        conexao.close()


def _coleta_fake(
    chamadas: list[str], tabela: str, registros: list[dict[str, Any]]
) -> Callable[[duckdb.DuckDBPyConnection], Awaitable[ResultadoSync]]:
    """Coleta que troca o download pela gravação, como o sync faz depois de baixar."""

    async def coleta(conexao: duckdb.DuckDBPyConnection) -> ResultadoSync:
        chamadas.append(tabela)
        return _gravar(conexao, tabela, registros)

    return coleta


def _trocar_coletas(
    monkeypatch: pytest.MonkeyPatch,
    *,
    remedios: list[dict[str, Any]] | None = None,
    dispositivos: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Instala as duas coletas falsas e devolve a lista das que rodaram.

    Cada uma grava os registros dados na tabela da fonte; sem argumentos, grava
    um registro de teste em cada. A CLI guarda os nomes das coletas no próprio
    módulo, por isso o monkeypatch aponta para ``anvisa_mcp.cli``.
    """
    chamadas: list[str] = []
    planos = (
        ("sync_medicamentos", "medicamentos", remedios if remedios is not None else [_REMEDIO]),
        (
            "sync_dispositivos_medicos",
            "dispositivos_medicos",
            dispositivos
            if dispositivos is not None
            else [_dispositivo("1", "SOFTWARE X", dias=10, descricao="software de laudo")],
        ),
    )
    for nome, tabela, registros in planos:
        monkeypatch.setattr(cli, nome, _coleta_fake(chamadas, tabela, registros))
    return chamadas


# --- fontes -----------------------------------------------------------------


def test_fontes_com_url_confirmada_mostra_a_url() -> None:
    """Fonte com URL confirmada entra na lista com a URL e a descrição."""
    resultado = CliRunner().invoke(cli.app, ["fontes"])

    assert resultado.exit_code == 0, resultado.output
    assert "URL NÃO CONFIRMADA" not in resultado.stdout
    assert "como confirmar" not in resultado.stdout
    for chave, fonte in FONTES.items():
        assert fonte.url is not None
        assert f"{chave}: {fonte.url}" in resultado.stdout
        assert fonte.descricao in resultado.stdout


def test_fontes_sem_url_confirmada_diz_como_confirmar(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fonte cuja URL saiu do ar entra como não confirmada, com a pista de onde reconfirmar."""
    sem_url = replace(MEDICAMENTOS, url=None)
    monkeypatch.setattr(
        cli, "FONTES", {sem_url.chave: sem_url, DISPOSITIVOS_MEDICOS.chave: DISPOSITIVOS_MEDICOS}
    )

    resultado = CliRunner().invoke(cli.app, ["fontes"])

    assert resultado.exit_code == 0, resultado.output
    assert f"{MEDICAMENTOS.chave}: URL NÃO CONFIRMADA" in resultado.stdout
    assert f"  como confirmar: {MEDICAMENTOS.onde_encontrar}" in resultado.stdout
    assert MEDICAMENTOS.descricao in resultado.stdout
    assert f"{DISPOSITIVOS_MEDICOS.chave}: {DISPOSITIVOS_MEDICOS.url}" in resultado.stdout
    assert resultado.stdout.count("como confirmar") == 1


# --- sync -------------------------------------------------------------------

# Sem rotas registradas: se alguma coleta escapar para a rede, o teste falha.
@respx.mock
@pytest.mark.parametrize(
    ("argumentos", "rodadas"),
    [
        (["sync"], ["medicamentos", "dispositivos_medicos"]),
        (["sync", "--fonte", "medicamentos"], ["medicamentos"]),
        (["sync", "--fonte", "dispositivos_medicos"], ["dispositivos_medicos"]),
    ],
)
def test_sync_fonte_escolhe_quais_coletas_rodam(
    ambiente: Path, monkeypatch: pytest.MonkeyPatch, argumentos: list[str], rodadas: list[str]
) -> None:
    """Sem --publicar a coleta escreve na base servida, e --fonte limita a quais tabelas."""
    chamadas = _trocar_coletas(monkeypatch)

    resultado = CliRunner().invoke(cli.app, argumentos)

    assert resultado.exit_code == 0, resultado.output
    assert chamadas == rodadas
    for tabela in ("medicamentos", "dispositivos_medicos"):
        rodou = tabela in rodadas
        assert (f"{tabela}: 1 novos, 0 atualizados" in resultado.stdout) == rodou
        assert _consultar(ambiente, f"SELECT count(*) FROM {tabela}") == [(int(rodou),)]
    assert not ambiente.with_name(ambiente.name + ".novo").exists()


@respx.mock
def test_sync_fonte_nao_configurada_avisa_em_amarelo_e_continua(
    ambiente: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fonte sem URL confirmada não derruba a coleta: avisa em amarelo e a outra roda."""
    # O sync real lê a fonte do módulo data.sync e recusa antes de baixar.
    monkeypatch.setattr("anvisa_mcp.data.sync.MEDICAMENTOS", replace(MEDICAMENTOS, url=None))
    chamadas: list[str] = []
    monkeypatch.setattr(
        cli, "sync_dispositivos_medicos", _coleta_fake(chamadas, "dispositivos_medicos", [])
    )

    resultado = CliRunner().invoke(cli.app, ["sync"], color=True)

    assert resultado.exit_code == 0, resultado.output
    assert chamadas == ["dispositivos_medicos"]
    assert f"{AMARELO}medicamentos: A fonte 'medicamentos' não tem URL confirmada" in (
        resultado.stdout
    )
    assert "dispositivos_medicos: 0 novos, 0 atualizados" in resultado.stdout
    assert _consultar(ambiente, "SELECT count(*) FROM medicamentos") == [(0,)]


@respx.mock
def test_sync_publicar_troca_a_base_e_guarda_a_anterior(
    ambiente: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Com --publicar a coleta vai para a cópia: a servida só muda na troca do fim."""
    _base_servida(ambiente, com_veredito=True)
    anterior = ambiente.with_name(ambiente.name + ".anterior")
    _trocar_coletas(monkeypatch, remedios=[{**_REMEDIO, "situacao": "Inativo"}], dispositivos=[])

    resultado = CliRunner().invoke(cli.app, ["sync", "--publicar", "--fonte", "medicamentos"])

    assert resultado.exit_code == 0, resultado.output
    assert "medicamentos: 0 novos, 1 atualizados" in resultado.stdout
    assert f"base publicada: {ambiente}" in resultado.stdout
    assert _consultar(
        ambiente, "SELECT situacao FROM medicamentos WHERE numero_registro = '9'"
    ) == [("Inativo",)]
    # A versão anterior guarda o que a servida tinha antes da troca.
    assert _consultar(
        anterior, "SELECT situacao FROM medicamentos WHERE numero_registro = '9'"
    ) == [(None,)]
    # O que não vem do arquivo de origem (aqui, o veredito em cache) atravessa a cópia.
    assert _vereditos(ambiente) == [("1", "veredito antigo", None)]
    assert not ambiente.with_name(ambiente.name + ".novo").exists()


def _servida_grande_e_coleta_arruinada(
    monkeypatch: pytest.MonkeyPatch, ambiente: Path
) -> None:
    """Base servida com vinte remédios e uma coleta que, ao rodar, deixa só um."""
    with conectar(ambiente) as conexao:
        conexao.executemany(
            "INSERT INTO medicamentos (numero_registro, nome_produto) VALUES (?, ?)",
            [[str(n), f"REMEDIO {n}"] for n in range(100, 120)],
        )

    async def coleta_arruinada(conexao: duckdb.DuckDBPyConnection) -> ResultadoSync:
        # O resultado de uma coleta que perdeu quase tudo antes de gravar.
        conexao.execute("DELETE FROM medicamentos")
        return _gravar(conexao, "medicamentos", [_REMEDIO])

    monkeypatch.setattr(cli, "sync_medicamentos", coleta_arruinada)
    monkeypatch.setattr(
        cli, "sync_dispositivos_medicos", _coleta_fake([], "dispositivos_medicos", [])
    )


@respx.mock
def test_sync_publicar_recusa_base_que_encolheu(
    ambiente: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Base nova muito menor que a servida não é trocada: sai com 1 e a servida fica intacta."""
    _servida_grande_e_coleta_arruinada(monkeypatch, ambiente)
    novo = ambiente.with_name(ambiente.name + ".novo")

    resultado = CliRunner().invoke(cli.app, ["sync", "--publicar"], color=True)

    assert resultado.exit_code == 1, resultado.output
    assert f"{VERMELHO}publicação recusada: " in resultado.stdout
    assert "base publicada" not in resultado.stdout
    assert _consultar(ambiente, "SELECT count(*) FROM medicamentos") == [(20,)]
    # A base recusada continua ao lado, e não há versão anterior.
    assert _consultar(novo, "SELECT count(*) FROM medicamentos") == [(1,)]
    assert not ambiente.with_name(ambiente.name + ".anterior").exists()


@respx.mock
def test_sync_forcar_publica_base_que_encolheu(
    ambiente: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--forcar publica mesmo a base suspeita, e a que estava servida vira a anterior."""
    _servida_grande_e_coleta_arruinada(monkeypatch, ambiente)

    resultado = CliRunner().invoke(cli.app, ["sync", "--publicar", "--forcar"])

    assert resultado.exit_code == 0, resultado.output
    assert f"base publicada: {ambiente}" in resultado.stdout
    assert _consultar(ambiente, "SELECT count(*) FROM medicamentos") == [(1,)]
    anterior = ambiente.with_name(ambiente.name + ".anterior")
    assert _consultar(anterior, "SELECT count(*) FROM medicamentos") == [(20,)]
    assert not ambiente.with_name(ambiente.name + ".novo").exists()


@respx.mock
@pytest.mark.parametrize(
    ("opcoes", "esperado"),
    [
        ([], None),
        (["--classificar", "--dias-classificacao", "30"], {"dias": 30, "reclassificar": False}),
        (["--classificar", "--reclassificar"], {"dias": 365, "reclassificar": True}),
    ],
)
def test_sync_classificar_so_roda_quando_pedido(
    ambiente: Path,
    monkeypatch: pytest.MonkeyPatch,
    opcoes: list[str],
    esperado: dict[str, object] | None,
) -> None:
    """--classificar entrega ao classificador a base em construção, com a janela pedida."""
    _trocar_coletas(monkeypatch, dispositivos=[])
    recebidos: list[dict[str, object]] = []

    async def classificador(
        caminho_db: str, config: Config, *, dias: int, reclassificar: bool = False
    ) -> int:
        recebidos.append({"caminho": caminho_db, "dias": dias, "reclassificar": reclassificar})
        return 3

    monkeypatch.setattr(cli, "_classificar_pendentes", classificador)

    resultado = CliRunner().invoke(cli.app, ["sync", "--publicar", *opcoes])

    assert resultado.exit_code == 0, resultado.output
    saida = resultado.stdout
    coleta = saida.index("medicamentos: 1 novos, 0 atualizados")
    troca = saida.index("base publicada")
    novo = str(ambiente.with_name(ambiente.name + ".novo"))
    if esperado is None:
        assert recebidos == []
        assert "classificados nesta coleta" not in saida
    else:
        assert recebidos == [{"caminho": novo, **esperado}]
        # A classificação vem depois da coleta e antes da troca.
        assert coleta < saida.index("classificados nesta coleta: 3") < troca
    assert not ambiente.with_name(ambiente.name + ".novo").exists()


@respx.mock
def test_sync_publicar_classifica_o_que_chegou_e_troca_com_o_veredito(
    ambiente: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Caminho do timer: coleta, classifica o que chegou e publica a base com o veredito junto."""
    _trocar_coletas(monkeypatch, remedios=[])
    rota = _llm_no_ar()

    resultado = CliRunner().invoke(cli.app, ["sync", "--publicar", "--classificar"])

    assert resultado.exit_code == 0, resultado.output
    assert "classificados nesta coleta: 1" in resultado.stdout
    assert f"base publicada: {ambiente}" in resultado.stdout
    assert rota.call_count == 1
    assert _vereditos(ambiente) == [("1", "laudo por software", True)]


# --- classificar ------------------------------------------------------------


@respx.mock
def test_classificar_avisa_quando_a_janela_passa_do_teto(
    ambiente: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Com mais candidatos do que o teto, avalia os mais recentes e diz quantos ficaram."""
    _base_servida(ambiente, com_veredito=False)
    with conectar(ambiente) as conexao:
        _gravar(
            conexao,
            "dispositivos_medicos",
            [_dispositivo("2", "SOFTWARE Y", dias=5, descricao="software de laudo")],
        )
    rota = _llm_no_ar()
    # O teto real, 5000, só é alcançável com milhares de chamadas ao LLM.
    monkeypatch.setattr(cli, "LIMITE_CLASSIFICACAO", 1)

    resultado = CliRunner().invoke(cli.app, ["classificar", "--dias", "30"], color=True)

    assert resultado.exit_code == 0, resultado.output
    assert f"{AMARELO}janela com 2 candidatos, avaliados os 1 mais recentes" in resultado.stdout
    assert "classificados agora: 1" in resultado.stdout
    assert rota.call_count == 1
    assert _vereditos(ambiente) == [("2", "laudo por software", True)]


# --- comandos que testam as tools fora do MCP -------------------------------


@respx.mock
def test_schema_conta_as_linhas_e_os_ausentes_da_ultima_coleta(ambiente: Path) -> None:
    """schema lista as tabelas com a contagem e marca o que não veio na última coleta."""
    _base_servida(ambiente, com_veredito=True)
    # A coleta seguinte trouxe só o remédio 10: o 9 ficou para trás.
    with conectar(ambiente) as conexao:
        conexao.execute(
            "UPDATE medicamentos SET atualizado_em = now() - INTERVAL '1 day' "
            "WHERE numero_registro = '9'"
        )
        conexao.execute(
            "INSERT INTO medicamentos (numero_registro, nome_produto) VALUES ('10', 'REMEDIO NOVO')"
        )

    resultado = CliRunner().invoke(cli.app, ["schema"])

    assert resultado.exit_code == 0, resultado.output
    assert json.loads(resultado.stdout) == {
        "classificacoes_samd": 1,
        "dispositivos_medicos": 1,
        "dispositivos_medicos_ausentes_na_ultima_coleta": 0,
        "medicamentos": 2,
        "medicamentos_ausentes_na_ultima_coleta": 1,
        "schema_meta": 1,
    }


@respx.mock
def test_medicamento_devolve_o_registro_da_base(ambiente: Path) -> None:
    """medicamento imprime, em JSON, a resposta da tool lida da base local."""
    _base_servida(ambiente, com_veredito=False)

    resultado = CliRunner().invoke(cli.app, ["medicamento", "REMEDIO"])

    assert resultado.exit_code == 0, resultado.output
    resposta = json.loads(resultado.stdout)
    assert resposta["fonte"] == "duckdb"
    assert resposta["termo_consultado"] == "REMEDIO"
    assert resposta["total"] == 1
    assert [registro["numero_registro"] for registro in resposta["resultados"]] == ["9"]


@respx.mock
def test_samd_classifica_pelo_llm_sem_gravar_na_base(ambiente: Path) -> None:
    """samd é só leitura: classifica para mostrar, e o cache continua vazio."""
    _base_servida(ambiente, com_veredito=False)
    rota = _llm_no_ar()

    resultado = CliRunner().invoke(cli.app, ["samd", "--dias", "30"])

    assert resultado.exit_code == 0, resultado.output
    resposta = json.loads(resultado.stdout)
    assert resposta["fonte"] == "duckdb"
    assert [item["numero_registro"] for item in resposta["resultados"]] == ["1"]
    assert resposta["resultados"][0]["classificacao"]["origem"] == "llm"
    assert "não ficam gravados" in resposta["aviso"]
    assert rota.call_count == 1
    assert _vereditos(ambiente) == []


@respx.mock
def test_llm_no_ar_responde(ambiente: Path) -> None:
    respx.get(f"{ENDPOINT}/models").mock(return_value=httpx.Response(200, json={"data": []}))
    conversa = respx.post(f"{ENDPOINT}/chat/completions").mock(
        return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": "  pronto  "}}]}
        )
    )

    resultado = CliRunner().invoke(cli.app, ["llm"])

    assert resultado.exit_code == 0, resultado.output
    assert "LLM respondeu: pronto" in resultado.stdout
    assert f"endpoint: {ENDPOINT}  modelo: modelo-de-teste" in resultado.stdout
    assert conversa.call_count == 1


@respx.mock
def test_llm_fora_do_ar_sai_com_erro(ambiente: Path) -> None:
    respx.get(f"{ENDPOINT}/models").mock(return_value=httpx.Response(503))

    resultado = CliRunner().invoke(cli.app, ["llm"], color=True)

    assert resultado.exit_code == 1
    assert f"{VERMELHO}LLM local fora do ar em {ENDPOINT}" in resultado.stdout
