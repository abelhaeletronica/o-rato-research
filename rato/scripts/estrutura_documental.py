"""Mapa editorial do Arrumar. Posições em caracteres do arquivo UTF-8 integral."""
from contextlib import closing
import hashlib
from pathlib import Path
import re
import sqlite3

from config_rato import SQLITE_BUSCA_PADRAO
from documentos_rato import extrair_frontmatter, hash_corpo_indexado

ROTULO = re.compile(
    r"(?i)^(?:(chapter|cap[ií]tulo|part|parte)\s+(?:\d+|[ivxlcdm]+)"
    r"|(introduction|introdução|prologue|prólogo|preface|prefácio|epilogue|epílogo|"
    r"afterword|posfácio|bibliografia|bibliography|references|referências(?: bibliográficas)?|"
    r"acknowledgements|agradecimentos|index|índice|sumário|contents))"
    r"(?:\s*[:.\-–—]\s*(.*))?$")
CAB = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*#*\s*$")


def assinatura_valida(nome):
    for pessoa in nome.split(";"):
        palavras = pessoa.split()
        if not 2 <= len(palavras) <= 8:
            return False
        for p in palavras:
            if p in ("de", "da", "dos", "das", "do", "e", "van", "von"):
                continue
            if not p[0].isupper() or not p.rstrip(".").replace("-", "").isalpha():
                return False
    return True


def _linhas(texto):
    pos = 0
    bloco = None
    for numero, linha in enumerate(texto.splitlines(keepends=True), 1):
        inicio = pos
        pos += len(linha)
        valor = linha.strip()
        if bloco:
            if valor.startswith(bloco) and not valor.strip(bloco[0]):
                bloco = None
            continue
        cerca = re.match(r"(`{3,}|~{3,})", valor)
        if cerca:
            bloco = cerca[1]
        if valor:
            cab = CAB.match(linha)
            yield inicio, numero, cab[1] if cab else valor, bool(cab)


def reconhecer(texto):
    """As divisões explícitas prevalecem sobre a profundidade dos títulos."""
    _, corpo = extrair_frontmatter(texto, strip_corpo=False)
    base = len(texto) - len(corpo)
    linhas = list(_linhas(texto))
    secoes = []
    parte = None
    em_capitulo = False
    for i, (inicio, numero, rotulo, cab) in enumerate(linhas):
        if not cab or inicio < base:
            continue
        m = ROTULO.fullmatch(rotulo)
        if not m:
            continue
        chave = (m[1] or m[2]).casefold()
        tipo = "capitulo"
        if chave in ("part", "parte"):
            tipo = "parte"
        elif not m[1]:
            if chave in ("introduction", "introdução"):
                tipo = "introducao"
            elif chave in ("preface", "prefácio", "prólogo", "prologue"):
                tipo = "prefacio"
            elif chave in ("epilogue", "epílogo", "afterword", "posfácio"):
                tipo = "epilogo"
            else:
                tipo = "paratexto"
        titulo = m[3] or rotulo
        autor = ""
        j = i + 1
        if not m[3] and j < len(linhas):
            _, _, prox, subtitulo = linhas[j]
            if (subtitulo or tipo == "parte") and not ROTULO.fullmatch(prox) and len(prox) <= 300:
                titulo = prox
                j += 1
        if tipo not in ("parte", "paratexto") and j < len(linhas):
            _, _, nome, eh_titulo = linhas[j]
            nome = re.sub(r"(?i)^(?:by|por) +", "", nome.strip("*_"))
            if (not eh_titulo and assinatura_valida(nome)
                    and not re.match(r"(?i)^(?:edited by|organizado por|organização de|editors?)\b", nome)):
                autor = nome
        if tipo == "introducao" and em_capitulo and not autor:
            continue
        if tipo in ("parte", "epilogo", "prefacio"):
            parte = None
        if tipo != "paratexto":
            em_capitulo = tipo == "capitulo"
        if secoes:
            secoes[-1]["fim"] = inicio
        secoes.append(dict(secao_id=len(secoes)+1, secao_pai=parte, tipo=tipo,
                           titulo=titulo, autor=autor, linha=numero, inicio=inicio, fim=len(texto),
                           confianca="assinatura" if autor else "somente_titulo"))
        if tipo == "parte":
            parte = len(secoes)
    return secoes


def atualizar(conn, raiz, rel, *, exigir=False, gravar=True):
    """Só projeta originais aprovados. Nunca escreve nas tabelas de recuperação."""
    if Path(rel).parent != Path("textos-limpos"):
        return []
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_linhas'").fetchone():
        if exigir:
            raise ValueError("Índice P6 indisponível.")
        return []
    dados = (raiz / rel).read_bytes()
    texto = dados.decode("utf-8")
    sha = hashlib.sha256(dados).hexdigest()
    corpo = extrair_frontmatter(texto.replace("\r\n", "\n").replace("\r", "\n"))[1]
    linha = conn.execute("""SELECT p.doc_uid,d.id FROM documentos d
        JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual'
        JOIN p6_documentos p ON p.doc_uid=l.doc_uid
        WHERE d.caminho=? AND d.hash=? AND p.caminho_atual=d.caminho
        AND p.natureza='markdown_fonte' AND p.localizacao_estado='presente'
        AND p.aprovado_sha256=d.hash AND p.estado_sha256=d.hash
        AND p.experimental=0 AND p.habitual=1""", (str(rel), hash_corpo_indexado(corpo))).fetchone()
    if not linha:
        if exigir:
            raise ValueError(f"Original sem aprovação atual no índice: {rel}")
        return []
    uid, did = linha
    secoes = reconhecer(texto)
    if gravar:
        conn.execute("""CREATE TABLE IF NOT EXISTS estrutura_documental (
            doc_uid TEXT NOT NULL, documento_id INTEGER REFERENCES documentos(id) ON DELETE CASCADE,
            fonte_sha256 TEXT NOT NULL, secao_id INTEGER NOT NULL, secao_pai INTEGER,
            tipo TEXT NOT NULL, titulo TEXT NOT NULL, autor TEXT NOT NULL, linha INTEGER NOT NULL,
            inicio INTEGER NOT NULL, fim INTEGER NOT NULL, confianca TEXT NOT NULL,
            PRIMARY KEY(doc_uid,secao_id))""")
        conn.execute("DELETE FROM estrutura_documental WHERE doc_uid=? OR documento_id=?", (uid, did))
        conn.executemany("""INSERT INTO estrutura_documental VALUES
            (:uid,:did,:sha,:secao_id,:secao_pai,:tipo,:titulo,:autor,:linha,:inicio,:fim,:confianca)""",
            [dict(s, uid=uid, did=did, sha=sha) for s in secoes])
        if (raiz / rel).read_bytes() != dados:
            raise ValueError(f"Original alterado durante o reconhecimento: {rel}")
    return secoes


def localizar(conn, uid, sha, inicio, fim):
    if not uid or not sha or not 0 <= inicio < fim:
        return None
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='estrutura_documental'").fetchone():
        return None
    linhas = conn.execute("""SELECT tipo,titulo,autor,inicio,fim,secao_id,secao_pai
        FROM estrutura_documental WHERE doc_uid=? AND fonte_sha256=? AND inicio<? AND fim>?
        ORDER BY inicio""", (uid, sha, fim, inicio)).fetchall()
    if not linhas:
        return None
    tipo, titulo, autor, a, b, sid, pai = linhas[0]
    if len(linhas) != 1 or a > inicio or b < fim:
        return {"tipo": "misto", "secoes": [r[5] for r in linhas]}
    return dict(tipo=tipo, titulo=titulo, autor=autor, secao_id=sid, secao_pai=pai)


def consultar(raiz, uid, sha, inicio, fim):
    db = Path(raiz) / SQLITE_BUSCA_PADRAO
    if not uid or not db.is_file():
        return None
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return localizar(conn, uid, sha, inicio, fim)
