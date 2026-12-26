"""Extração e persistência conservadora de identificadores bibliográficos.

O módulo não resolve identificadores externamente e não altera documentos do
corpus. A execução padrão é dry-run; ``--aplicar`` grava somente a tabela
``obra_identificadores``.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable


TIPOS = {"doi", "isbn", "issn", "arxiv"}
PAPEIS = {"proprio", "citado", "ambiguo", "malformado"}
CONFIANCAS = set("ABCDE")
STATUS = {"ativo", "candidatura", "rejeitado", "conflito"}

DOI_RE = re.compile(
    r"(?i)(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)?"
    r"10\.[0-9]{4,9}/[-._;()/:A-Za-z0-9]+"
)
DOI_SEED_RE = re.compile(r"(?i)(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)10\.[0-9]{4,9}/")
ISBN_RE = re.compile(
    r"(?i)\bISBN(?:-1[03])?\s*[:#]?\s*"
    r"(?:97[89][\s-]?)?[0-9][0-9\s-]{8,20}[0-9Xx]\b"
)
ISSN_RE = re.compile(r"(?i)\bISSN\s*[:#]?\s*\d{4}[- ]\d{3}[0-9Xx]\b")
ARXIV_RE = re.compile(
    r"(?i)\bar\s*Xiv\s*(?::|\.org/(?:abs/)?)\s*"
    r"[0-9]{4}\.\d{4,5}(?:v\d+)?\b|"
    r"\barxiv\.org/(?:abs/)?[0-9]{4}\.\d{4,5}(?:v\d+)?\b"
)


def agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def criar_schema_identificadores(conn: sqlite3.Connection) -> None:
    """Cria a camada sem impor unicidade global de identificadores."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS obra_identificadores (
            id INTEGER PRIMARY KEY,
            obra_id INTEGER NOT NULL,
            tipo TEXT NOT NULL,
            valor TEXT NOT NULL,
            valor_normalizado TEXT,
            papel TEXT NOT NULL,
            confianca TEXT NOT NULL,
            origem TEXT,
            documento_origem_id INTEGER,
            evidencia TEXT,
            status TEXT NOT NULL DEFAULT 'ativo',
            criado_em TEXT NOT NULL,
            atualizado_em TEXT NOT NULL,
            FOREIGN KEY (obra_id) REFERENCES obras(id),
            FOREIGN KEY (documento_origem_id) REFERENCES documentos(id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_obra_identificadores_obra
        ON obra_identificadores(obra_id)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_obra_identificadores_valor
        ON obra_identificadores(tipo, valor_normalizado)
        """
    )
    conn.commit()


def _normalizar_doi(valor: str) -> str:
    valor = valor.strip()
    valor = re.sub(r"(?i)^(?:https?://(?:dx\.)?doi\.org/|doi\s*:)", "", valor)
    valor = valor.strip()
    return valor.rstrip(".,;:!?)]}>\"'").lower()


def _isbn_normalizado(valor: str) -> str:
    return re.sub(r"[^0-9Xx]", "", valor).upper()


def _issn_normalizado(valor: str) -> str:
    return re.sub(r"[^0-9Xx]", "", valor).upper()


def _arxiv_normalizado(valor: str) -> str:
    valor = re.sub(r"(?i)^https?://arxiv\.org/(?:abs/)?", "", valor.strip())
    valor = re.sub(r"(?i)^ar\s*Xiv\s*:\s*", "", valor)
    return valor.strip().lower()


def validar_isbn(valor: str) -> bool:
    valor = _isbn_normalizado(valor)
    if len(valor) == 10:
        total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(valor))
        return total % 11 == 0
    if len(valor) == 13 and valor.isdigit():
        return sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(valor)) % 10 == 0
    return False


def validar_issn(valor: str) -> bool:
    valor = _issn_normalizado(valor)
    if len(valor) != 8:
        return False
    total = sum((8 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(valor))
    return total % 11 == 0


def _zonas(linhas: list[str], indice: int) -> str:
    if linhas and linhas[0].strip() == "---":
        fim = next((i for i in range(1, len(linhas)) if linhas[i].strip() == "---"), None)
        if fim is not None and indice < fim:
            return "frontmatter"
    refs = [
        i for i, linha in enumerate(linhas[: indice + 1])
        if re.search(r"(?i)^(?:#{1,6}\s*)?(?:references|bibliography|bibliograf(?:ia)?|refer[eê]ncias)\b", linha.strip())
    ]
    notas = [
        i for i, linha in enumerate(linhas[: indice + 1])
        if re.search(r"(?i)^(?:#{1,6}\s*)?(?:notes|notas)\b", linha.strip())
    ]
    if refs and (notas == [] or refs[-1] >= notas[-1]):
        return "referencias/bibliografia"
    if notas:
        return "notas"
    if indice < 10:
        return "primeiras 10 linhas"
    if indice < 30:
        return "primeiras 30 linhas"
    if indice < 120:
        return "bloco editorial/publicacao"
    return "corpo"


def _candidato(
    tipo: str,
    bruto: str,
    linha: int,
    zona: str,
    evidencia: str,
    valido: bool,
) -> dict[str, Any]:
    if tipo == "doi":
        normalizado = _normalizar_doi(bruto)
    elif tipo == "isbn":
        normalizado = _isbn_normalizado(bruto)
    elif tipo == "issn":
        normalizado = _issn_normalizado(bruto)
    else:
        normalizado = _arxiv_normalizado(bruto)

    if not valido:
        papel, confianca = "malformado", "E"
    elif zona in {"referencias/bibliografia", "notas"}:
        papel, confianca = "citado", "C"
    elif zona == "frontmatter" and tipo in {"doi", "isbn", "issn"}:
        papel, confianca = "proprio", "A"
    elif zona in {"primeiras 10 linhas", "primeiras 30 linhas", "bloco editorial/publicacao"}:
        papel, confianca = "proprio", "B"
    else:
        papel, confianca = "ambiguo", "D"
    return {
        "tipo": tipo,
        "valor_bruto": bruto,
        "valor_normalizado": normalizado,
        "linha": linha,
        "zona": zona,
        "evidencia": evidencia.strip()[:1000],
        "papel": papel,
        "confianca": confianca,
    }


def extrair_identificadores(texto: str) -> list[dict[str, Any]]:
    """Extrai candidatos sem consultar rede e sem atribuir obra."""
    linhas = texto.splitlines()
    encontrados: list[dict[str, Any]] = []
    for tipo, padrao in (("doi", DOI_RE), ("isbn", ISBN_RE), ("issn", ISSN_RE), ("arxiv", ARXIV_RE)):
        for match in padrao.finditer(texto):
            indice = texto[: match.start()].count("\n")
            evidencia = linhas[indice] if indice < len(linhas) else match.group(0)
            bruto = match.group(0)
            normalizado = (
                _normalizar_doi(bruto) if tipo == "doi" else
                _isbn_normalizado(bruto) if tipo == "isbn" else
                _issn_normalizado(bruto) if tipo == "issn" else
                _arxiv_normalizado(bruto)
            )
            valido = True
            if tipo == "doi":
                valido = bool(re.fullmatch(r"10\.[0-9]{4,9}/[-._;()/:A-Za-z0-9]+", normalizado))
                valido = valido and len(normalizado.split("/", 1)[1]) >= 3
                # Espaço interno depois de um prefixo DOI é OCR, não correção segura.
                linha_fim = texto.find("\n", match.start())
                linha_fim = len(texto) if linha_fim < 0 else linha_fim
                trecho = texto[match.start() : linha_fim]
                # Só rejeita quando o token capturado termina no ponto em que
                # o OCR costuma separar o sufixo (``j. jclepro`` ou ``. x``).
                if (
                    normalizado.endswith(".")
                    or normalizado.endswith("/j")
                    or re.search(r"\.\s+[A-Za-z](?:\W|$)", trecho)
                ) and re.search(r"10\.[0-9]{4,9}/[^\n]{0,35}\s+[A-Za-z0-9]", trecho, re.I):
                    valido = False
            elif tipo == "isbn":
                valido = validar_isbn(normalizado)
            elif tipo == "issn":
                valido = validar_issn(normalizado)
            encontrados.append(_candidato(tipo, bruto, indice + 1, _zonas(linhas, indice), evidencia, valido))

    # Registra sementes DOI explicitamente malformadas que o tokenizador não
    # consegue capturar inteiro, como ``10.1016/j. jclepro...``.
    capturados = {(x["linha"], x["tipo"]) for x in encontrados}
    for match in DOI_SEED_RE.finditer(texto):
        indice = texto[: match.start()].count("\n")
        linha = indice + 1
        if (linha, "doi") in capturados:
            continue
        evidencia = linhas[indice] if indice < len(linhas) else match.group(0)
        encontrados.append(_candidato("doi", evidencia.strip(), linha, _zonas(linhas, indice), evidencia, False))
    return sorted(encontrados, key=lambda x: (x["linha"], x["tipo"]))


def _caminho_documento(caminho: str, raiz: Path) -> Path:
    p = Path(caminho)
    return p if p.is_absolute() else raiz / p


def _conflito(conn: sqlite3.Connection, candidato: dict[str, Any], obra_id: int) -> list[dict[str, Any]]:
    if not candidato.get("valor_normalizado"):
        return []
    rows = conn.execute(
        """
        SELECT * FROM obra_identificadores
         WHERE tipo = ? AND valor_normalizado = ? AND obra_id <> ?
        """,
        (candidato["tipo"], candidato["valor_normalizado"], obra_id),
    ).fetchall()
    return [dict(row) for row in rows]


def _ja_registrado(conn: sqlite3.Connection, obra_id: int, candidato: dict[str, Any], documento_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM obra_identificadores
         WHERE obra_id = ? AND tipo = ? AND valor_normalizado = ?
           AND documento_origem_id = ? AND papel = ?
        """,
        (obra_id, candidato["tipo"], candidato["valor_normalizado"], documento_id, candidato["papel"]),
    ).fetchone()
    return dict(row) if row else None


def analisar_documentos(
    conn: sqlite3.Connection,
    raiz: Path,
    documentos: Iterable[sqlite3.Row] | None = None,
) -> list[dict[str, Any]]:
    if documentos is None:
        documentos = conn.execute(
            "SELECT id, caminho, obra_id, papel FROM documentos ORDER BY id"
        ).fetchall()
    saida: list[dict[str, Any]] = []
    for documento in documentos:
        doc = dict(documento)
        caminho = _caminho_documento(doc["caminho"], raiz)
        if not caminho.exists() or not caminho.is_file():
            continue
        try:
            texto = caminho.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for candidato in extrair_identificadores(texto):
            candidato.update(
                documento_origem_id=doc["id"],
                obra_id=doc["obra_id"],
                caminho=doc["caminho"],
            )
            candidato["origem"] = "extrator-local"
            candidato["conflitos"] = (
                _conflito(conn, candidato, doc["obra_id"])
                if doc["obra_id"] is not None
                and candidato["confianca"] in {"A", "B"}
                and _tabela_existe(conn)
                else []
            )
            candidato["existente"] = (
                _ja_registrado(conn, doc["obra_id"], candidato, doc["id"])
                if doc["obra_id"] is not None and _tabela_existe(conn)
                else None
            )
            saida.append(candidato)
    return saida


def _tabela_existe(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='obra_identificadores'"
    ).fetchone() is not None


def religar_origens_p6(conn: sqlite3.Connection, raiz: Path) -> dict[str, int]:
    """Religa candidaturas órfãs somente com identidade P6 e evidência material única.

    Integra a transação da reprojeção P6; nunca cria identificadores nem altera
    seu estado editorial. Uma fonte homônima ou uma coincidência de caminho não
    constitui evidência suficiente.
    """
    from config_rato import pertence_ao_corpus
    from documentos_rato import hash_corpo_indexado, ler_documento_indexado

    if not _tabela_existe(conn) or not all(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name=?", (t,)
    ).fetchone() for t in ("p6_linhas", "p6_documentos")):
        return {"religados": 0, "incertos": 0}
    orfaos = conn.execute(
        "SELECT * FROM obra_identificadores WHERE documento_origem_id IS NULL "
        "AND origem='extrator-local' AND papel='proprio' AND status<>'rejeitado'"
    ).fetchall()
    candidatos: dict[tuple[int, str, str, str, str], set[int]] = {}
    obras_recuperadas: dict[int, int] = {}
    for row in conn.execute(
        "SELECT d.id, d.caminho, d.hash, d.obra_id, p.doc_uid, p.aprovado_sha256, "
        "p.caminho_atual, p.natureza, p.rato_id FROM documentos d "
        "JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual' "
        "JOIN p6_documentos p ON p.doc_uid=l.doc_uid "
        "WHERE p.natureza='markdown_fonte' "
        "AND p.localizacao_estado='presente'"
    ):
        doc_id, caminho, sha, obra_id, uid, aprovado, atual, _, rato_id = row
        if obra_id is None and rato_id:
            obras = conn.execute("SELECT id FROM obras WHERE rato_id=?", (rato_id,)).fetchall()
            if len(obras) == 1:
                obra_id = obras[0][0]
                obras_recuperadas[doc_id] = obra_id
        if obra_id is None:
            continue
        rel = Path(caminho)
        if (caminho != atual or not aprovado or sha != aprovado
                or rel.parent.as_posix() != "textos-limpos" or not pertence_ao_corpus(rel)):
            continue
        fonte = _caminho_documento(caminho, raiz)
        if not fonte.is_file() or fonte.is_symlink():
            continue
        try:
            doc = ler_documento_indexado(fonte)
            if hash_corpo_indexado(doc.corpo) != sha:
                continue
            extraidos = extrair_identificadores(fonte.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        for item in extraidos:
            if item["papel"] != "proprio" or not item["valor_normalizado"]:
                continue
            chave = (obra_id, item["tipo"], item["valor_normalizado"], item["papel"], item["evidencia"])
            candidatos.setdefault(chave, set()).add(doc_id)
    religados = incertos = 0
    for row in orfaos:
        chave = (row["obra_id"], row["tipo"], row["valor_normalizado"], row["papel"], row["evidencia"])
        possiveis = candidatos.get(chave, set())
        if len(possiveis) != 1:
            incertos += 1
            continue
        doc_id = next(iter(possiveis))
        duplicado = conn.execute(
            "SELECT 1 FROM obra_identificadores WHERE id<>? AND obra_id=? AND tipo=? "
            "AND valor_normalizado=? AND papel=? AND documento_origem_id=?",
            (row["id"], row["obra_id"], row["tipo"], row["valor_normalizado"], row["papel"], doc_id),
        ).fetchone()
        if duplicado:
            incertos += 1
            continue
        if doc_id in obras_recuperadas:
            conn.execute("UPDATE documentos SET obra_id=? WHERE id=? AND obra_id IS NULL",
                         (obras_recuperadas[doc_id], doc_id))
        conn.execute("UPDATE obra_identificadores SET documento_origem_id=?, atualizado_em=? WHERE id=?",
                     (doc_id, agora(), row["id"]))
        religados += 1
    return {"religados": religados, "incertos": incertos}


def plano_persistencia(conn: sqlite3.Connection, candidatos: list[dict[str, Any]]) -> dict[str, Any]:
    inseriveis: list[dict[str, Any]] = []
    recusados: list[dict[str, Any]] = []
    vistos: set[tuple[Any, ...]] = set()
    for candidato in candidatos:
        if candidato["confianca"] == "A" and candidato["papel"] == "proprio" and candidato["obra_id"] is not None:
            chave = (candidato["obra_id"], candidato["tipo"], candidato["valor_normalizado"], candidato["documento_origem_id"], candidato["papel"])
            if chave in vistos:
                recusados.append({**candidato, "motivo": "duplicata na mesma execução"})
                continue
            vistos.add(chave)
            inseriveis.append({**candidato, "status": "conflito" if candidato["conflitos"] else "ativo"})
        elif candidato["confianca"] == "B" and candidato["papel"] == "proprio" and candidato["obra_id"] is not None:
            chave = (candidato["obra_id"], candidato["tipo"], candidato["valor_normalizado"], candidato["documento_origem_id"], candidato["papel"])
            if chave in vistos:
                recusados.append({**candidato, "motivo": "duplicata na mesma execução"})
                continue
            vistos.add(chave)
            inseriveis.append({**candidato, "status": "conflito" if candidato["conflitos"] else "candidatura"})
        else:
            recusados.append(candidato)

    # Conflitos também podem surgir dentro do próprio dry-run, antes de
    # qualquer linha existir na tabela. Nunca funde as obras; marca todas as
    # candidaturas envolvidas para auditoria.
    por_valor: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in inseriveis:
        por_valor.setdefault((item["tipo"], item["valor_normalizado"]), []).append(item)
    for grupo in por_valor.values():
        obras = {item["obra_id"] for item in grupo}
        if len(obras) > 1:
            for item in grupo:
                item["conflitos"] = [
                    {"obra_id": outro["obra_id"], "documento_origem_id": outro["documento_origem_id"]}
                    for outro in grupo if outro["obra_id"] != item["obra_id"]
                ]
                item["status"] = "conflito"
    return {
        "candidatos": candidatos,
        "inseriveis": inseriveis,
        "recusados": recusados,
        "existentes": [x for x in inseriveis if x.get("existente")],
        "conflitos": [x for x in inseriveis if x.get("conflitos")],
    }


def aplicar_plano(conn: sqlite3.Connection, plano: dict[str, Any]) -> dict[str, int]:
    criar_schema_identificadores(conn)
    instante = agora()
    inseridos = 0
    existentes = 0
    conflitos = 0
    for candidato in plano["inseriveis"]:
        if candidato.get("existente"):
            existentes += 1
            continue
        if candidato["status"] == "conflito":
            conflitos += 1
        conn.execute(
            """
            INSERT INTO obra_identificadores (
                obra_id, tipo, valor, valor_normalizado, papel, confianca,
                origem, documento_origem_id, evidencia, status, criado_em, atualizado_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidato["obra_id"], candidato["tipo"], candidato["valor_bruto"],
                candidato["valor_normalizado"], candidato["papel"], candidato["confianca"],
                candidato.get("origem"), candidato["documento_origem_id"], candidato["evidencia"],
                candidato["status"], instante, instante,
            ),
        )
        inseridos += 1
    conn.commit()
    return {"inseridos": inseridos, "existentes": existentes, "conflitos": conflitos}


def identificadores_da_obra(conn: sqlite3.Connection, obra_id: int) -> list[dict[str, Any]]:
    if not _tabela_existe(conn):
        return []
    return [dict(row) for row in conn.execute(
        "SELECT * FROM obra_identificadores WHERE obra_id = ? ORDER BY tipo, id", (obra_id,)
    )]


def obras_por_identificador(conn: sqlite3.Connection, tipo: str, valor_normalizado: str) -> list[dict[str, Any]]:
    if not _tabela_existe(conn):
        return []
    return [dict(row) for row in conn.execute(
        "SELECT * FROM obra_identificadores WHERE tipo = ? AND valor_normalizado = ? ORDER BY obra_id, id",
        (tipo, valor_normalizado),
    )]


def candidaturas_da_obra(conn: sqlite3.Connection, obra_id: int) -> list[dict[str, Any]]:
    if not _tabela_existe(conn):
        return []
    return [dict(row) for row in conn.execute(
        "SELECT * FROM obra_identificadores WHERE obra_id = ? AND status = 'candidatura' ORDER BY id",
        (obra_id,),
    )]


def _relatorio(plano: dict[str, Any]) -> None:
    contagem = Counter((x["confianca"], x["papel"]) for x in plano["candidatos"])
    print("DRY-RUN IDENTIFICADORES BIBLIOGRÁFICOS")
    print("candidatos:", len(plano["candidatos"]))
    print("por classe:", dict(sorted(contagem.items())))
    print("registros a inserir:", len(plano["inseriveis"]))
    print("já existentes:", len(plano["existentes"]))
    print("conflitos:", len(plano["conflitos"]))
    print("C/D/E excluídos:", sum(x["confianca"] in {"C", "D", "E"} for x in plano["recusados"]))
    for item in plano["inseriveis"]:
        print({k: item.get(k) for k in ("obra_id", "documento_origem_id", "tipo", "valor_normalizado", "confianca", "status", "zona", "caminho")})
    for item in plano["conflitos"]:
        print("CONFLITO", item["valor_normalizado"], item["obra_id"], item["conflitos"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("rato/biblioteca_referencias.sqlite"))
    parser.add_argument("--raiz", type=Path, default=Path("."))
    parser.add_argument("--aplicar", action="store_true", help="persiste A e B após o dry-run")
    args = parser.parse_args(argv)
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        candidatos = analisar_documentos(conn, args.raiz)
        plano = plano_persistencia(conn, candidatos)
        _relatorio(plano)
        if args.aplicar:
            resultado = aplicar_plano(conn, plano)
            print("APLICAÇÃO", resultado)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
