"""Índice lexical por documento aprovado, ligado à identidade P6."""
from __future__ import annotations

import hashlib
from contextlib import closing
import sqlite3
from pathlib import Path

from banco_rato import bloqueio_indice
from config_rato import ficheiro_regular, pertence_ao_corpus
from documentos_rato import extrair_frontmatter, hash_corpo_indexado
from fts_esquema import DDL_BASE as DDL
import fts_integral_v2 as v2


def existe(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documentos_fts_proveniencia'"
    ).fetchone() is not None


def candidatos(conn, raiz):
    """Só fontes atuais com aprovação e hash do corpo confirmados."""
    linhas = conn.execute("""
        SELECT d.id,d.caminho,d.hash,d.identidade_status,d.obra_id,
               o.rato_id AS obra_rato_id,p.doc_uid,p.rato_id,p.aprovado_sha256
          FROM documentos d JOIN p6_linhas l ON l.documento_id=d.id
          JOIN p6_documentos p ON p.doc_uid=l.doc_uid
          LEFT JOIN obras o ON o.id=d.obra_id
         WHERE p.natureza='markdown_fonte' AND l.papel_linha='atual'
           AND p.localizacao_estado='presente' AND p.experimental=0 AND p.habitual=1
           AND p.caminho_atual=d.caminho ORDER BY d.id
    """).fetchall()
    aceites, pendentes = {}, {}
    for r in linhas:
        rel = Path(r["caminho"])
        motivo = None
        if (rel.parent.as_posix() != "textos-limpos" or not pertence_ao_corpus(rel)
                or not ficheiro_regular(raiz, rel)):
            motivo = "fonte indisponível ou fora do corpus"
        elif not r["aprovado_sha256"] or r["aprovado_sha256"] != r["hash"]:
            motivo = "aprovação ausente ou divergente"
        else:
            try:
                bruto = (raiz / rel).read_bytes()
                _, corpo = extrair_frontmatter(bruto.decode("utf-8"))
                if hash_corpo_indexado(corpo) != r["hash"]:
                    motivo = "conteúdo divergente"
            except (OSError, UnicodeError, ValueError):
                motivo = "falha de leitura"
        if motivo:
            pendentes[r["id"]] = motivo
            continue
        # A ligação bibliográfica só é publicada quando as duas identidades concordam.
        rato_id = (r["rato_id"] if r["identidade_status"] == "confirmada"
                   and r["rato_id"] and r["rato_id"] == r["obra_rato_id"] else None)
        estado = (r["doc_uid"], rato_id, str(rel), r["hash"], hashlib.sha256(bruto).hexdigest())
        aceites[r["id"]] = (estado, corpo)
    return aceites, pendentes


def _estado(conn):
    if not existe(conn):
        return {}
    return {r[0]: tuple(r[1:]) for r in conn.execute("""
        SELECT documento_id,doc_uid,rato_id,caminho,corpo_sha256,ficheiro_sha256
          FROM documentos_fts_proveniencia
    """)}


def diagnosticar(db: Path, raiz: Path):
    if not db.is_file():
        raise ValueError("Base inexistente.")
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        if v2.ativo(conn):
            docs, excluidos = v2.candidatos(conn, raiz)
            atual = _estado(conn)
            meta = {r[0]: tuple(r[1:]) for r in conn.execute(
                "SELECT documento_id,natureza,aprovado,experimental,habitual FROM documentos_fts_meta")}
            return dict(ativo=True, versao=2, elegiveis=len(docs), indexados=len(atual),
                        atualizar=sum(atual.get(k) != p or meta.get(k) != m for k, (p, m, _) in docs.items()),
                        retirar=len(set(atual)-set(docs)), excluidos=excluidos)
        docs, pendentes = candidatos(conn, raiz)
        atual = _estado(conn)
        return dict(ativo=existe(conn), elegiveis=len(docs), indexados=len(atual),
                    atualizar=sum(atual.get(k) != v[0] for k, v in docs.items()),
                    retirar=len(set(atual) - set(docs)),
                    sem_obra_confirmada=sum(v[0][1] is None for v in docs.values()),
                    pendentes=list(pendentes.values()).count("aprovação ausente ou divergente"),
                    motivos={m: list(pendentes.values()).count(m) for m in set(pendentes.values())})
    finally:
        conn.close()


def sincronizar(db: Path, raiz: Path):
    """Atualiza apenas as tabelas deste índice numa transação."""
    if not db.is_file():
        raise ValueError("Base inexistente.")
    with bloqueio_indice(db):
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE")
            if v2.ativo(conn):
                resultado = v2.sincronizar_conn(conn, raiz)
                conn.commit()
                return resultado
            docs, pendentes = candidatos(conn, raiz)
            for sql in DDL:
                conn.execute(sql)
            anterior = _estado(conn)
            retirados = set(anterior) - set(docs)
            mudados = [k for k, (estado, _) in docs.items() if anterior.get(k) != estado]
            for k in retirados | set(mudados):
                conn.execute("DELETE FROM documentos_fts_proveniencia WHERE documento_id=?", (k,))
                # Remove também uma eventual linha órfã do índice.
                conn.execute("DELETE FROM documentos_fts_integral WHERE rowid=?", (k,))
            for k in mudados:
                estado, corpo = docs[k]
                conn.execute("INSERT INTO documentos_fts_integral(rowid,texto) VALUES (?,?)", (k, corpo))
                conn.execute("INSERT INTO documentos_fts_proveniencia VALUES (?,?,?,?,?,?)", (k, *estado))
            if conn.execute("SELECT count(*) FROM documentos_fts_integral").fetchone()[0] != len(docs):
                raise RuntimeError("Contagem do índice integral divergente.")
            conn.commit()
            return dict(indexados=len(docs), atualizados=len(mudados), retirados=len(retirados),
                        sem_obra_confirmada=sum(v[0][1] is None for v in docs.values()),
                        pendentes=len(pendentes))
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


def sincronizar_se_ativo(db: Path, raiz: Path):
    if not db.is_file():
        return None
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not existe(conn):
            return None
    return sincronizar(db, raiz)
