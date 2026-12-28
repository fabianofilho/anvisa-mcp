"""Queries SQL reutilizáveis sobre o DuckDB local."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import duckdb


def _visto_na_ultima_coleta(tabela: str) -> str:
    """Expressão SQL: esta linha apareceu no arquivo da coleta mais recente?

    O upsert é o único jeito de uma linha ganhar ``atualizado_em = now()``, e o
    ``now()`` do DuckDB é constante dentro da transação, então todas as linhas
    presentes no arquivo compartilham o mesmo timestamp, e o máximo da tabela é
    o horário da última coleta.

    Isso importa porque o upsert **não remove**: um registro que a Anvisa tirou
    da publicação continua na base com a situação antiga. Sem esta marca, a tool
    devolveria um registro possivelmente cancelado como se ainda valesse, que é
    o pior erro que ela pode cometer.
    """
    return f"(atualizado_em >= (SELECT max(atualizado_em) FROM {tabela})) AS visto_na_ultima_coleta"


def _escapar_like(texto: str) -> str:
    """Neutraliza os curingas do LIKE no termo digitado.

    Sem isso, buscar "%" ou "_" casa com a base inteira (32.752 linhas numa
    chamada), e um nome com sublinhado casaria qualquer caractere na posição.
    """
    return texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_SO_PONTUACAO_DE_NUMERO = re.compile(r"^[\d.\-/\s]+$")


def numeros_de_registro_candidatos(termo: str) -> list[str]:
    """Números de registro que o termo pode estar citando.

    A base guarda o número só com dígitos (9, para o produto). Quem pergunta
    costuma copiar do rótulo com pontos ("1.0582.0010") ou o número de 13
    dígitos da apresentação, cujos 9 primeiros são o registro do produto.
    Termo com letra não é número de registro: devolve lista vazia.
    """
    if not _SO_PONTUACAO_DE_NUMERO.match(termo.strip()):
        return []
    digitos = re.sub(r"\D", "", termo)
    if not digitos:
        return []
    candidatos = [digitos]
    if len(digitos) == 13:
        candidatos.append(digitos[:9])
    return candidatos


def _condicao_medicamento(termo: str) -> tuple[str, list[Any]]:
    """A mesma condição na busca e na contagem.

    Se divergirem, o total deixa de descrever o conjunto que foi paginado.
    Casa por substring no nome comercial ou no princípio ativo e, quando o termo
    tem cara de número, também pelo número de registro exato.
    """
    padrao = f"%{_escapar_like(termo.strip())}%"
    condicao = (
        "strip_accents(lower(nome_produto)) LIKE strip_accents(lower(?)) ESCAPE '\\' "
        "OR strip_accents(lower(coalesce(principio_ativo, ''))) "
        "LIKE strip_accents(lower(?)) ESCAPE '\\'"
    )
    parametros: list[Any] = [padrao, padrao]
    numeros = numeros_de_registro_candidatos(termo)
    if numeros:
        condicao += f" OR numero_registro IN ({', '.join('?' for _ in numeros)})"
        parametros.extend(numeros)
    return condicao, parametros


# Dose: número (com vírgula ou ponto) que começa a palavra, seguido ou não de
# unidade e de "por quanto" ("250mg/5ml", "100 ui/ml"). O "(?<!\w)" é o que deixa
# "b12" em paz: o 12 não começa palavra.
_DOSE = re.compile(
    r"(?<!\w)\d+(?:[.,]\d+)?(?:\s*(?:mcg|mg|ml|ui|g|%))?"
    r"(?:\s*/\s*(?:\d+(?:[.,]\d+)?\s*)?(?:ml|mg|g|dose))?(?!\w)",
    re.IGNORECASE,
)
_SEPARADORES_DE_PALAVRA = re.compile(r"[\s,;/+()]+")
# "sem" fica de fora: descartá-lo faria "dipirona sem cafeína" achar as que têm cafeína.
_CONECTIVOS = frozenset({"e", "de", "da", "do", "com"})


def _sem_dose(termo: str) -> str:
    """O termo sem os pedaços de dose ("500 mg", "0,5%", "10mg/ml").

    A base não guarda dose, então "dipirona 500 mg" nunca casa como trecho. A
    pontuação que sobra sozinha sai junto: a barra de "400/80" não é nome.
    """
    return " ".join(p for p in _DOSE.sub(" ", termo).split() if re.search(r"\w", p))


def _palavras(termo: str) -> list[str]:
    """As palavras do termo, sem conectivos (e, de, da, do, com)."""
    partes = _SEPARADORES_DE_PALAVRA.split(termo)
    return [p for p in partes if p and p.lower() not in _CONECTIVOS]


def _condicao_por_palavras(palavras: list[str]) -> tuple[str, list[Any]]:
    """Todas as palavras, em qualquer ordem, cada uma no nome ou no princípio ativo.

    Palavra de 3 letras ou mais casa por trecho. Palavra de 1 ou 2 letras só
    casa inteira: "d" como trecho casaria quase qualquer nome, e "vitamina d"
    traria a vitamina C.
    """
    nome = "strip_accents(lower(nome_produto))"
    ativo = "strip_accents(lower(coalesce(principio_ativo, '')))"
    partes: list[str] = []
    parametros: list[Any] = []
    for palavra in palavras:
        if len(palavra) >= 3:
            padrao = f"%{_escapar_like(palavra)}%"
            partes.append(
                f"({nome} LIKE strip_accents(lower(?)) ESCAPE '\\' "
                f"OR {ativo} LIKE strip_accents(lower(?)) ESCAPE '\\')"
            )
        else:
            padrao = r"\b" + re.escape(palavra) + r"\b"
            partes.append(
                f"(regexp_matches({nome}, strip_accents(lower(?))) "
                f"OR regexp_matches({ativo}, strip_accents(lower(?))))"
            )
        parametros.extend([padrao, padrao])
    return " AND ".join(partes), parametros


@dataclass(frozen=True)
class BuscaMedicamento:
    """A tentativa de busca que valeu: condição, parâmetros e o que foi procurado."""

    condicao: str
    parametros: list[Any]
    procurado: list[str]
    dose_ignorada: bool


def _contar_com(conexao: duckdb.DuckDBPyConnection, condicao: str, parametros: list[Any]) -> int:
    linha = conexao.execute(
        f"SELECT count(*) FROM medicamentos WHERE {condicao}", parametros
    ).fetchone()
    return int(linha[0]) if linha else 0


def resolver_busca(conexao: duckdb.DuckDBPyConnection, termo: str) -> BuscaMedicamento:
    """Escolhe como buscar: termo inteiro, termo sem dose ou palavras soltas.

    Fica com a primeira tentativa que casa algo. Se nenhuma casar, devolve a
    do termo inteiro, para o resultado vazio ser o de sempre.
    """
    inteiro = termo.strip()
    condicao, parametros = _condicao_medicamento(termo)
    primeira = BuscaMedicamento(condicao, parametros, [inteiro], False)
    if _contar_com(conexao, condicao, parametros) > 0:
        return primeira

    dose_removida = _DOSE.search(inteiro) is not None
    sem_dose = _sem_dose(inteiro) if dose_removida else inteiro
    # Vazio quando o termo era só número (ex.: registro com pontos que não existe):
    # buscar isso casaria a base inteira.
    if dose_removida and sem_dose:
        condicao, parametros = _condicao_medicamento(sem_dose)
        if _contar_com(conexao, condicao, parametros) > 0:
            return BuscaMedicamento(condicao, parametros, [sem_dose], True)

    palavras = _palavras(sem_dose)
    if len(palavras) >= 2:
        condicao, parametros = _condicao_por_palavras(palavras)
        if _contar_com(conexao, condicao, parametros) > 0:
            return BuscaMedicamento(condicao, parametros, palavras, dose_removida)

    return primeira


def buscar_medicamentos(
    conexao: duckdb.DuckDBPyConnection,
    termo: str,
    *,
    limite: int = 20,
) -> list[dict[str, Any]]:
    """Busca por nome comercial, princípio ativo ou número de registro.

    Nome e princípio ativo casam por substring sem acento e sem caixa. Registros
    ativos vêm primeiro: dois terços da base são inativos, e quem pergunta "qual
    o status de X" normalmente quer saber do que ainda vale. Depois, nomes mais
    curtos, que tendem a ser o produto em si e não uma apresentação específica.
    """
    busca = resolver_busca(conexao, termo)
    condicao, parametros = busca.condicao, busca.parametros
    return _para_dicts(
        conexao.execute(
            f"""
            SELECT numero_registro, nome_produto, principio_ativo, empresa_detentora,
                   situacao, data_situacao, categoria,
                   {_visto_na_ultima_coleta("medicamentos")}
            FROM medicamentos
            WHERE {condicao}
            ORDER BY (lower(coalesce(situacao, '')) = 'ativo') DESC,
                     length(nome_produto), nome_produto
            LIMIT ?
            """,
            [*parametros, limite],
        )
    )


def contar_medicamentos(conexao: duckdb.DuckDBPyConnection, termo: str) -> int:
    """Quantos registros casam no total, ignorando o limite de exibição.

    Sem este número, a resposta diz "20 resultados" tanto para um termo com 20
    registros quanto para um com 557, e quem lê conclui que são 20 no país.
    """
    busca = resolver_busca(conexao, termo)
    return _contar_com(conexao, busca.condicao, busca.parametros)


def total_de_linhas(conexao: duckdb.DuckDBPyConnection, tabela: str) -> int:
    """Linhas da tabela, ou 0 quando ela nem existe.

    Separa "a base nunca foi sincronizada" (dado de exemplo é aceitável, com
    aviso) de "a base tem dados e nada casou" (a resposta certa é lista vazia).
    """
    try:
        linha = conexao.execute(f"SELECT count(*) FROM {tabela}").fetchone()
    except duckdb.CatalogException:
        return 0
    return int(linha[0]) if linha else 0


def ultima_coleta(conexao: duckdb.DuckDBPyConnection, tabela: str) -> datetime | None:
    """Quando a tabela foi atualizada pela última coleta.

    É o ``max(atualizado_em)``: o upsert grava ``now()`` em toda linha presente
    no arquivo, então esse máximo é a hora da coleta mais recente que trouxe
    dados. Quem consulta precisa disso para saber se o sync parou.

    **Volta com fuso.** O DuckDB guarda ``TIMESTAMP`` sem fuso e devolve um
    datetime ingênuo. O campo ``coletado_em`` das tools é declarado como
    ``date-time``, que é RFC 3339 e exige offset, então um datetime ingênuo faz
    o cliente MCP recusar a resposta inteira, não só esse campo. Em 12/10/2026
    as duas tools deste servidor estavam assim, e o conector público também: por
    curl o dado aparecia, por um cliente que valida vinha erro.

    O offset anexado é o da máquina, e não UTC, porque o valor É hora local: ele
    nasce de ``current_timestamp`` na mesma máquina que serve. Carimbar UTC aqui
    erraria por três horas e seria pior que o erro de formato.
    """
    try:
        linha = conexao.execute(f"SELECT max(atualizado_em) FROM {tabela}").fetchone()
    except duckdb.CatalogException:
        return None
    if not linha or linha[0] is None:
        return None
    valor = linha[0]
    if not isinstance(valor, datetime):
        return None
    return valor.astimezone() if valor.tzinfo is None else valor


# Termos que indicam que o registro pode ser software, já como expressão regular
# (sintaxe RE2 do DuckDB). O "\b" antes obriga começo de palavra: sem ele, "CAD"
# casava dentro de MARCADOR, APLICADOR, LUBRIFICADO e CADEIA, e na base real 226
# dos 315 candidatos de dez anos só entravam por isso. O "\b" depois exige a
# palavra inteira e vale só para as siglas: como começo de palavra, "CAD" acharia
# "CADEIA", e "APP", nomes como "APPLE".
#
# SaMD é raro: dos 1.832 registros Classe III/IV do último ano, 13 mencionam
# software. Sem este filtro, os primeiros N por data são cânulas e parafusos, e
# a busca por SaMD nunca alcança um candidato, gastando uma chamada de LLM em
# cada um deles.
TERMOS_SOFTWARE = (
    r"\bSOFTWARE",  # acha "softwares", "software-based"
    r"\bALGORITMO",
    r"\bINTELIG",  # inteligência, intelligent
    r"\bAPRENDIZADO",
    r"\bMACHINE LEARNING",
    r"\bAPLICATIVO",
    r"\bAPP\b",
    r"\bPROGRAMA DE COMPUTADOR",
    r"\bCAD(?:\b|\d)",  # computer-aided detection/diagnosis; também CAD4TB, com número colado
    r"\bPROCESSAMENTO DE IMAGEM",
    r"\bANALISE DE IMAGEM",
    r"\bANÁLISE DE IMAGEM",
)

# Todos os termos num padrão só: a consulta chama regexp_matches uma vez, e não
# uma por termo. "(?i)" é o "sem diferenciar maiúscula", letra acentuada incluída.
_PADRAO_SOFTWARE = "(?i)(?:" + "|".join(TERMOS_SOFTWARE) + ")"


def _condicao_no_periodo(
    *, dias: int, classes: tuple[str, ...], apenas_software: bool
) -> tuple[str, list[Any]]:
    """A mesma condição na busca e na contagem de dispositivos.

    Se divergirem, o total deixa de descrever o conjunto que foi paginado. Com
    ``apenas_software``, entra o pré-filtro de software sobre descrição mais
    nome do produto; o padrão vai por parâmetro, como qualquer outro valor.
    """
    condicoes = ["data_registro >= ?", f"classe_risco IN ({', '.join('?' for _ in classes)})"]
    parametros: list[Any] = [date.today() - timedelta(days=dias), *classes]
    if apenas_software:
        condicoes.append("regexp_matches(coalesce(descricao, '') || ' ' || nome_produto, ?)")
        parametros.append(_PADRAO_SOFTWARE)
    return " AND ".join(condicoes), parametros


def dispositivos_no_periodo(
    conexao: duckdb.DuckDBPyConnection,
    *,
    dias: int,
    classes: tuple[str, ...] = ("III", "IV"),
    limite: int = 200,
    apenas_software: bool = False,
) -> list[dict[str, Any]]:
    """Dispositivos registrados nos últimos ``dias``, nas classes de risco dadas.

    Com ``apenas_software``, mantém só registros cujo texto sugere software. É um
    filtro por palavra-chave, então troca recall por custo: um produto que use IA
    sem dizer nenhum desses termos fica de fora. Quem chama precisa dizer isso a
    quem perguntou.
    """
    condicao, parametros = _condicao_no_periodo(
        dias=dias, classes=classes, apenas_software=apenas_software
    )
    return _para_dicts(
        conexao.execute(
            f"""
            SELECT numero_registro, nome_produto, empresa_detentora, classe_risco,
                   situacao, data_registro, descricao,
                   {_visto_na_ultima_coleta("dispositivos_medicos")}
            FROM dispositivos_medicos
            WHERE {condicao}
            -- numero_registro desempata: sem ele, registros com a mesma data
            -- saem em ordem arbitrária e o LIMIT devolve um conjunto diferente
            -- a cada chamada, furando o cache de classificação.
            ORDER BY data_registro DESC, numero_registro
            LIMIT ?
            """,
            [*parametros, limite],
        )
    )


def contar_dispositivos_no_periodo(
    conexao: duckdb.DuckDBPyConnection,
    *,
    dias: int,
    classes: tuple[str, ...] = ("III", "IV"),
    apenas_software: bool = False,
) -> int:
    """Quantos dispositivos existem na janela, ignorando o limite de análise.

    A tool classifica no máximo ``limite`` registros por chamada, e sem este
    número a resposta não distingue "havia 12 no período" de "havia 900 e eu vi
    os 50 mais recentes". A segunda leitura, tratada como a primeira, vira
    contagem errada de quantos SaMD foram registrados no período.
    """
    condicao, parametros = _condicao_no_periodo(
        dias=dias, classes=classes, apenas_software=apenas_software
    )
    linha = conexao.execute(
        f"SELECT count(*) FROM dispositivos_medicos WHERE {condicao}", parametros
    ).fetchone()
    return int(linha[0]) if linha else 0


_CACHE_COLUNAS = (
    "numero_registro, usa_ia, confianca, justificativa, modelo, classificado_em, evidencia_confere"
)
# Sem a coluna nova, que so existe depois da migracao rodar.
_CACHE_COLUNAS_ANTIGAS = (
    "numero_registro, usa_ia, confianca, justificativa, modelo, classificado_em"
)


def classificacao_em_cache(
    conexao: duckdb.DuckDBPyConnection,
    numero_registro: str,
) -> dict[str, Any] | None:
    """Classificação já calculada para esse registro, se houver.

    Tolera base anterior à coluna ``evidencia_confere``. Sem isso, quem
    atualizasse o código antes de rodar a coleta veria a consulta falhar e a tool
    cair para dados de exemplo, que é a pior forma de errar aqui: a resposta
    continua vindo, com cara de real.
    """
    for colunas in (_CACHE_COLUNAS, _CACHE_COLUNAS_ANTIGAS):
        try:
            linhas = _para_dicts(
                conexao.execute(
                    f"SELECT {colunas} FROM classificacoes_samd WHERE numero_registro = ?",
                    [numero_registro],
                )
            )
        except duckdb.Error:
            continue
        return linhas[0] if linhas else None
    return None


def dispositivos_com_veredito_sem_evidencia(
    conexao: duckdb.DuckDBPyConnection, *, limite: int
) -> list[dict[str, Any]]:
    """Dispositivos cujo veredito em cache é anterior à checagem de evidência.

    Não passa pelo filtro de software nem por janela de datas: parte desses
    vereditos veio de consultas com ``apenas_software=False``, e a varredura da
    coleta, que usa o filtro, nunca os alcançaria.
    """
    return _para_dicts(
        conexao.execute(
            f"""
            SELECT d.numero_registro, d.nome_produto, d.empresa_detentora, d.classe_risco,
                   d.situacao, d.data_registro, d.descricao,
                   {_visto_na_ultima_coleta("dispositivos_medicos")}
            FROM classificacoes_samd c
            JOIN dispositivos_medicos d USING (numero_registro)
            WHERE c.evidencia_confere IS NULL
            ORDER BY d.data_registro DESC, d.numero_registro
            LIMIT ?
            """,
            [limite],
        )
    )


def gravar_classificacao(
    conexao: duckdb.DuckDBPyConnection,
    *,
    numero_registro: str,
    usa_ia: bool,
    confianca: float,
    justificativa: str,
    modelo: str,
    evidencia_confere: bool | None = None,
) -> None:
    """Grava (ou atualiza) a classificação de um registro."""
    conexao.execute(
        """
        INSERT INTO classificacoes_samd
            (numero_registro, usa_ia, confianca, justificativa, modelo, evidencia_confere)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT (numero_registro) DO UPDATE SET
            usa_ia = excluded.usa_ia,
            confianca = excluded.confianca,
            justificativa = excluded.justificativa,
            modelo = excluded.modelo,
            evidencia_confere = excluded.evidencia_confere,
            classificado_em = now()
        """,
        [numero_registro, usa_ia, confianca, justificativa, modelo, evidencia_confere],
    )


def _para_dicts(resultado: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    colunas = [d[0] for d in resultado.description or []]
    return [dict(zip(colunas, linha, strict=True)) for linha in resultado.fetchall()]


def ausentes_na_ultima_coleta(conexao: duckdb.DuckDBPyConnection, tabela: str) -> int:
    """Quantos registros da base não apareceram no arquivo da última coleta.

    Um número diferente de zero não é erro: é a Anvisa tendo removido registros
    da publicação, provavelmente por cancelamento. Mas é informação que precisa
    chegar a quem consulta.
    """
    linha = conexao.execute(
        f"SELECT count(*) FROM {tabela} "
        f"WHERE atualizado_em < (SELECT max(atualizado_em) FROM {tabela})"
    ).fetchone()
    return int(linha[0]) if linha else 0
