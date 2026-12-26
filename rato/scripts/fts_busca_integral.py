"""Busca FTS integral v2. SQL de filtros é exclusivamente interno.

Fonte canónica no o-rato. O rato-infrastructure inclui uma cópia idêntica
para implantação independente do MCP. Verificar com verificar_fts_compartilhado.py.
"""
import math
import sqlite3
import unicodedata
from collections import Counter
from contextlib import closing

def palavras_consulta(consulta):
    import re
    palavras = list(dict.fromkeys(re.findall(r"[^\W_]+(?:-[^\W_]+)*", consulta.lower())))
    funcionais = {"a", "o", "as", "os", "e", "de", "da", "do", "das", "dos", "em", "na", "no",
                  "nas", "nos", "com", "por", "para", "que", "se", "como", "uma", "um", "aquele",
                  "aquela", "entre", "the", "and", "of", "in", "with", "to", "is", "an"}
    return ([p for p in palavras if p not in funcionais] or palavras)[:20]

def ativo(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name='documentos_fts_versao'").fetchone() is not None

GRUPOS = {
    "fontes_aprovadas": "m.natureza='markdown_fonte' AND m.aprovado=1 AND m.experimental=0 AND m.habitual=1",
    "fontes": "m.natureza='markdown_fonte' AND m.experimental=0 AND m.habitual=1",
    "fichas": "m.natureza='ficha' AND m.experimental=0 AND m.habitual=1",
    "leituras": "m.natureza='leitura' AND m.experimental=0 AND m.habitual=1",
    "habitual": "m.experimental=0 AND m.habitual=1",
    "tudo": "1",
}

def pontuar(conn, consulta, grupo="fontes_aprovadas", *, filtro="1", parametros=(), limite=20):
    """Consulta OR de palavras/frases literais. filtro é SQL interno sobre d/m, nunca entrada do utilizador."""
    palavras = palavras_consulta(consulta)
    if not palavras:
        return []
    expressao = " OR ".join('"' + p + '"' for p in palavras)
    # Tokenização SQLite idêntica à do índice, incluindo diacríticos e hífens.
    with closing(sqlite3.connect(":memory:")) as tmp:
        tmp.executescript("CREATE VIRTUAL TABLE f USING fts5(t); CREATE VIRTUAL TABLE v USING fts5vocab(f, instance);")
        frases = []
        for p in palavras:
            tmp.execute("DELETE FROM f")
            tmp.execute("INSERT INTO f(rowid,t) VALUES (1,?)", (p,))
            frase = tuple(r[0] for r in tmp.execute("SELECT term FROM v ORDER BY offset"))
            if frase:
                frases.append(frase)
    cond = f"({GRUPOS[grupo]}) AND ({filtro})"
    # A identidade atual faz parte do escopo, inclusive se P6 foi removido.
    base = """ FROM documentos_fts_meta m JOIN documentos d ON d.id=m.documento_id
        JOIN documentos_fts_proveniencia v ON v.documento_id=d.id
        JOIN p6_linhas l ON l.documento_id=d.id AND l.doc_uid=v.doc_uid AND l.papel_linha='atual'
        JOIN p6_documentos p ON p.doc_uid=l.doc_uid
        AND v.caminho=d.caminho AND v.corpo_sha256=d.hash AND p.estado_sha256=d.hash
        AND p.localizacao_estado='presente' AND p.natureza=m.natureza
        AND p.experimental=m.experimental AND p.habitual=m.habitual
        AND (p.aprovado_sha256 IS d.hash)=m.aprovado """
    escopo = {did: tokens for did, tokens, p6, caminho in conn.execute(
        "SELECT m.documento_id,m.tokens,p.caminho_atual,d.caminho" + base + " WHERE " + cond, parametros)
        if p6 is not None and unicodedata.normalize("NFC", p6) == unicodedata.normalize("NFC", caminho)}
    n = len(escopo)
    if not n:
        return []
    media = sum(escopo.values()) / n
    if not media:
        return []
    candidatos = {r[0]: escopo[r[0]] for r in conn.execute(
        "SELECT rowid FROM documentos_fts_integral WHERE documentos_fts_integral MATCH ?", (expressao,))
        if r[0] in escopo}
    if not candidatos:
        return []
    frequencias = {}
    for termo in {t for frase in frases for t in frase}:
        frequencias[termo] = {doc: n for doc, n in conn.execute(
            "SELECT doc,count(*) FROM documentos_fts_vocab WHERE term=? GROUP BY doc", (termo,))
            if doc in escopo}
    notas = Counter()
    for frase in frases:
        if len(frase) == 1:
            freq = frequencias[frase[0]]
        else:
            pos = {}
            for termo in set(frase):
                pos[termo] = {}
                for doc, off in conn.execute(
                        "SELECT doc,offset FROM documentos_fts_vocab WHERE term=?", (termo,)):
                    if doc in escopo:
                        pos[termo].setdefault(doc, set()).add(off)
            freq = {doc: sum(all(off+i in pos[t].get(doc, ()) for i, t in enumerate(frase[1:], 1))
                             for off in offsets) for doc, offsets in pos[frase[0]].items()}
        df = sum(v > 0 for v in freq.values())
        idf = math.log((n-df+0.5)/(df+0.5))
        if idf <= 0:
            idf = 1e-6
        for doc, tamanho in candidatos.items():
            f = freq.get(doc, 0)
            if f:
                notas[doc] -= idf * (f*2.2)/(f+1.2*(0.25+0.75*tamanho/media))
    return [(doc, notas[doc]) for doc in sorted(candidatos, key=lambda d: (notas[d], d))[:limite]]

def excerto(conn, doc, consulta):
    palavras = palavras_consulta(consulta)
    if not palavras:
        return ""
    expr = " OR ".join('"' + p + '"' for p in palavras)
    row = conn.execute("""SELECT snippet(documentos_fts_integral,0,'','',' … ',64)
        FROM documentos_fts_integral WHERE documentos_fts_integral MATCH ? AND rowid=?""", (expr, doc)).fetchone()
    return row[0] if row else ""

def trecho_literal(conn, doc, consulta, janela=600):
    """Recorte contíguo do corpo indexado e offsets em caracteres, sem marcas FTS."""
    palavras = palavras_consulta(consulta)
    if not palavras:
        return None
    expr = " OR ".join('"' + p + '"' for p in palavras)
    corpo = conn.execute("SELECT texto FROM documentos_fts_integral WHERE rowid=?", (doc,)).fetchone()
    if not corpo:
        return None
    corpo = corpo[0]
    marca = "\x01RATO_INICIO\x02"
    fim = "\x01RATO_FIM\x02"
    while marca in corpo or fim in corpo:
        marca += "_"
        fim += "_"
    row = conn.execute("""SELECT highlight(documentos_fts_integral,0,?,?)
        FROM documentos_fts_integral WHERE documentos_fts_integral MATCH ? AND rowid=?""",
        (marca, fim, expr, doc)).fetchone()
    if row and "\x00" in corpo and (
            marca not in row[0] or row[0].replace(marca, "").replace(fim, "") != corpo):
        # highlight() pode omitir texto depois de NUL. A substituição por
        # espaço mantém os offsets em caracteres do corpo original.
        with closing(sqlite3.connect(":memory:")) as tmp:
            tmp.execute("CREATE VIRTUAL TABLE documentos_fts_integral USING fts5(texto)")
            tmp.execute("INSERT INTO documentos_fts_integral(rowid,texto) VALUES (?,?)",
                        (doc, corpo.replace("\x00", " ")))
            recorte = trecho_literal(tmp, doc, consulta, janela)
        if recorte is None:
            raise RuntimeError("Destaque FTS não reproduzido após tratar NUL")
        a, b = recorte["inicio_corpo"], recorte["fim_corpo"]
        return dict(texto=corpo[a:b], inicio_corpo=a, fim_corpo=b)
    if not row or marca not in row[0]:
        return None
    pos = row[0].index(marca)
    if row[0].replace(marca, "").replace(fim, "") != corpo:
        raise RuntimeError("Destaque FTS não corresponde ao corpo")
    a, b = max(0, pos-janela//3), min(len(corpo), pos+janela*2//3)
    return dict(texto=corpo[a:b], inicio_corpo=a, fim_corpo=b)
