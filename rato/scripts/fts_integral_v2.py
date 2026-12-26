"""Índice integral v2. Um único FTS, proveniência P6 e estatísticas por grupo."""
import hashlib
import math
import sqlite3
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path

from config_rato import fonte_para_indexacao, ficheiro_regular
from documentos_rato import extrair_frontmatter, hash_corpo_indexado
from fts_busca_integral import ativo
from fts_esquema import DDL_BASE, DDL_V2 as DDL


def candidatos(conn, raiz):
    dados, excluidos = {}, {}
    rows = conn.execute("""SELECT d.id,d.caminho,d.hash,d.identidade_status,o.rato_id AS obra_rato_id,
        l.doc_uid,p.rato_id,p.natureza,p.caminho_atual,p.estado_sha256,p.aprovado_sha256,
        p.localizacao_estado,p.experimental,p.habitual
        FROM documentos d JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual'
        JOIN p6_documentos p ON p.doc_uid=l.doc_uid LEFT JOIN obras o ON o.id=d.obra_id
        WHERE p.natureza='markdown_fonte' AND p.experimental=0 AND p.habitual=1
          AND p.aprovado_sha256=d.hash ORDER BY d.id""")
    nfc = lambda s: unicodedata.normalize("NFC", s or "")
    for r in rows:
        rel = Path(r["caminho"])
        motivo = None
        if not fonte_para_indexacao(rel) or not ficheiro_regular(raiz, rel):
            motivo = "caminho"
        elif (nfc(r["caminho_atual"]) != nfc(r["caminho"]) or r["localizacao_estado"] != "presente"
              or r["estado_sha256"] != r["hash"]):
            motivo = "p6"
        else:
            try:
                bruto = (raiz / rel).read_bytes()
                _, corpo = extrair_frontmatter(bruto.decode("utf-8"))
                if hash_corpo_indexado(corpo) != r["hash"]:
                    motivo = "hash"
            except (OSError, UnicodeError, ValueError):
                motivo = "leitura"
        if motivo:
            excluidos[r["id"]] = motivo
            continue
        rato_id = r["rato_id"] if r["identidade_status"] == "confirmada" and r["rato_id"] == r["obra_rato_id"] else None
        prov = (r["doc_uid"], rato_id, str(rel), r["hash"], hashlib.sha256(bruto).hexdigest())
        meta = (r["natureza"], int(bool(r["aprovado_sha256"]) and r["aprovado_sha256"] == r["hash"]),
                int(r["experimental"]), int(r["habitual"]))
        dados[r["id"]] = (prov, meta, corpo)
    return dados, excluidos

def contar_tokens(corpos):
    # Mesmo tokenizer unicode61 usado pelo índice; staging exclusivamente em RAM.
    with closing(sqlite3.connect(":memory:")) as c:
        c.executescript("CREATE VIRTUAL TABLE f USING fts5(texto); CREATE VIRTUAL TABLE v USING fts5vocab(f, instance);")
        c.executemany("INSERT INTO f(rowid,texto) VALUES (?,?)", corpos)
        return dict(c.execute("SELECT doc,count(*) FROM v GROUP BY doc"))

def sincronizar_conn(conn, raiz):
    for sql in (*DDL_BASE, *DDL):
        conn.execute(sql)
    conn.execute("INSERT OR IGNORE INTO documentos_fts_versao VALUES (2)")
    dados, excluidos = candidatos(conn, raiz)
    atual = {r[0]: tuple(r[1:]) for r in conn.execute("""SELECT v.documento_id,v.doc_uid,v.rato_id,v.caminho,
        v.corpo_sha256,v.ficheiro_sha256,m.natureza,m.aprovado,m.experimental,m.habitual
        FROM documentos_fts_proveniencia v LEFT JOIN documentos_fts_meta m ON m.documento_id=v.documento_id""")}
    novos = {k: (*p, *m) for k, (p, m, _) in dados.items()}
    alterados = [k for k in dados if novos[k] != atual.get(k)]
    removidos = set(atual) - set(dados)
    tamanhos = contar_tokens((k, dados[k][2]) for k in alterados) if alterados else {}
    for k in removidos | set(alterados):
        conn.execute("DELETE FROM documentos_fts_proveniencia WHERE documento_id=?", (k,))
        conn.execute("DELETE FROM documentos_fts_integral WHERE rowid=?", (k,))
    for k in alterados:
        prov, meta, corpo = dados[k]
        conn.execute("INSERT INTO documentos_fts_integral(rowid,texto) VALUES (?,?)", (k, corpo))
        conn.execute("INSERT INTO documentos_fts_proveniencia VALUES (?,?,?,?,?,?)", (k, *prov))
        conn.execute("INSERT INTO documentos_fts_meta VALUES (?,?,?,?,?,?)", (k, *meta, tamanhos.get(k, 0)))
    if conn.execute("SELECT count(*) FROM documentos_fts_integral").fetchone()[0] != len(dados):
        raise RuntimeError("Contagem integral divergente")
    return dict(indexados=len(dados), atualizados=len(alterados), retirados=len(removidos), excluidos=excluidos)
