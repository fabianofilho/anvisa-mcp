"""Base de exemplo para provar os cartões: o mesmo conteúdo serve ao teste e à renderização.

As respostas vêm das ferramentas de verdade, chamadas pelo servidor, e não de JSON escrito à mão:
um campo com nome errado no cartão aparece aqui e não só no Claude.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from anvisa_mcp.store.db import aplicar_schema, conectar
from anvisa_mcp.store.queries import gravar_classificacao


def montar_base(caminho: Path) -> str:
    """Cria um DuckDB com medicamentos e dispositivos de exemplo e devolve o caminho."""
    destino = str(caminho / "widgets.duckdb")
    hoje = date.today()
    with conectar(destino) as conexao:
        aplicar_schema(conexao)
        for numero, nome, ativo, empresa, vence, categoria in [
            (
                "1.0582.0010",
                "DIPIRONA GOTAS",
                "Ativo",
                "LABORATÓRIO UM LTDA",
                hoje + timedelta(days=900),
                "Genérico",
            ),
            (
                "1.0582.0011",
                "DIPIRONA SÓDICA COMPRIMIDO",
                "Inativo",
                "LABORATÓRIO DOIS S.A.",
                date(2021, 6, 30),
                "Similar",
            ),
            (
                "1.0582.0012",
                "DIPIRONA MONOIDRATADA SOLUÇÃO",
                "Ativo",
                "LABORATÓRIO TRÊS",
                date(2020, 1, 31),
                "Novo",
            ),
            (
                "1.0582.0013",
                "DIPIRONA XAROPE",
                "Ativo",
                "LABORATÓRIO QUATRO",
                hoje + timedelta(days=60),
                "Genérico",
            ),
        ]:
            conexao.execute(
                """
                INSERT INTO medicamentos
                    (numero_registro, nome_produto, principio_ativo, empresa_detentora,
                     situacao, data_situacao, categoria)
                VALUES (?, ?, 'dipirona', ?, ?, ?, ?)
                """,
                [numero, nome, empresa, ativo, vence, categoria],
            )
        for numero, nome, descricao, veredito in [
            ("8.1", "SOFTWARE DETECTOR DE NÓDULOS", "Software de detecção por rede neural", True),
            ("8.2", "SOFTWARE DE GESTÃO DE IMAGENS", "Software de armazenamento de imagens", False),
        ]:
            conexao.execute(
                """
                INSERT INTO dispositivos_medicos
                    (numero_registro, nome_produto, empresa_detentora, classe_risco,
                     situacao, data_registro, descricao)
                VALUES (?, ?, 'HEALTHTECH LTDA', 'III', 'VIGENTE', ?, ?)
                """,
                [numero, nome, hoje - timedelta(days=5), descricao],
            )
            gravar_classificacao(
                conexao,
                numero_registro=numero,
                usa_ia=veredito,
                confianca=0.9 if veredito else 0.8,
                justificativa="Texto do registro cita rede neural."
                if veredito
                else "Só armazena imagens.",
                modelo="modelo-de-teste",
                evidencia_confere=veredito,
            )
        conexao.execute(
            """
            INSERT INTO dispositivos_medicos
                (numero_registro, nome_produto, empresa_detentora, classe_risco,
                 situacao, data_registro, descricao)
            VALUES ('8.3', 'SOFTWARE SEM VEREDITO', 'HEALTHTECH LTDA', 'IV', 'VIGENTE',
                    ?, 'Software')
            """,
            [hoje - timedelta(days=9)],
        )
        # Cada INSERT avulso ganha um relógio próprio e só o último pareceria "visto na última
        # coleta". Na base real o upsert da coleta carimba todas as linhas de uma vez.
        for tabela in ("medicamentos", "dispositivos_medicos"):
            conexao.execute(
                f"UPDATE {tabela} SET atualizado_em = (SELECT max(atualizado_em) FROM {tabela})"
            )
        # Um registro que a Anvisa tirou da publicação: continua na base, marcado como ausente.
        conexao.execute(
            "UPDATE medicamentos SET atualizado_em = atualizado_em - INTERVAL 2 DAY "
            "WHERE numero_registro IN ('1.0582.0011', '1.0582.0013')"
        )
    return destino
