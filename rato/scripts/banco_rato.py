"""Infraestrutura compartilhada de conexão, schema e indexação SQLite/FTS."""

from __future__ import annotations

import json
import threading
import fcntl
from contextlib import contextmanager
from datetime import datetime
import re
import sqlite3
from pathlib import Path
from typing import Callable

from config_rato import PASTAS_DO_CORPUS, ficheiro_regular, pertence_ao_corpus, indexacao_permitida, descoberta_permitida, exigir_corpus_na_base_ativa, arquivo_da_conexao
from identidade_operacional import garantir_schema_identidade
from documentos_rato import hash_corpo_indexado, quebrar_chunks_textuais


# Metadado operacional reservado. O formato histórico embedding_json continua uma lista.
ESPACO_VETORIAL_SQLITE = "_espaco_vetorial_sqlite"

_locks_locais: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_profundidade = threading.local()


@contextmanager
def bloqueio_indice(db: Path, *, nao_bloqueante: bool = False):
    """Bloqueio cooperativo comum aos escritores do SQLite.

    Reentrante no mesmo thread para permitir poda e indexação na mesma operação.
    O lock de ficheiro coordena processos; SQLite continua a proteger transações.
    """
    chave = str(Path(db).resolve())
    with _locks_guard:
        trava_local = _locks_locais.setdefault(chave, threading.RLock())
    with trava_local:
        profundidades = getattr(_profundidade, "valores", None)
        if profundidades is None:
            profundidades = _profundidade.valores = {}
        if chave in profundidades:
            profundidades[chave] += 1
            try:
                yield
            finally:
                profundidades[chave] -= 1
            return
        trava = Path(chave + ".arrumar.lock")
        trava.parent.mkdir(parents=True, exist_ok=True)
        with trava.open("a+b") as arquivo:
            fcntl.flock(arquivo, fcntl.LOCK_EX | (fcntl.LOCK_NB if nao_bloqueante else 0))
            profundidades[chave] = 1
            try:
                yield
            finally:
                del profundidades[chave]
                fcntl.flock(arquivo, fcntl.LOCK_UN)


def estado_documento_indexado(conn: sqlite3.Connection, caminho: Path):
    documento = conn.execute(
        "SELECT id, hash, titulo, tipo, meta_json, obra_id, papel, "
        "deriva_de_documento_id, identidade_status FROM documentos WHERE caminho = ?",
        (str(caminho),),
    ).fetchone()
    return documento, chunks_indexados(conn, documento["id"]) if documento else []


def validar_identidade_existente(existente, identidade: dict) -> None:
    """Não substitui nem confirma silenciosamente vínculos já estabelecidos."""
    if existente is None:
        return
    for campo in ("obra_id", "papel", "deriva_de_documento_id"):
        novo = identidade.get(campo)
        antigo = existente[campo]
        if (campo == "papel" and antigo == "outro" and existente["obra_id"] is None
                and identidade.get("obra_id") is not None):
            continue  # enriquecimento de legado, ainda sem confirmar a identidade
        if novo is not None and antigo is not None and novo != antigo:
            raise ValueError(f"Identidade ou proveniência divergente: {campo}")


def persistir_documento_indexado(conn, doc, doc_hash, existente, corpo_igual, meta,
                                 chunks, vetores=None, faltam=None, *,
                                 substituir_fn=None):
    """Persistência comum dos documentos e chunks no SQLite/FTS."""
    faltam = faltam or {}
    meta_json = json.dumps(meta, ensure_ascii=False)
    obra_id = doc.meta.get("obra_id")
    papel = doc.meta.get("papel")
    deriva = doc.meta.get("deriva_de_documento_id")
    status_identidade = "confirmada" if existente is None and obra_id is not None else None
    if existente:
        documento_id = existente["id"]
        conn.execute(
            "UPDATE documentos SET titulo=?, tipo=?, hash=?, palavras=?, meta_json=?, atualizado_em=?, "
            "obra_id=COALESCE(?,obra_id), papel=COALESCE(?,papel), "
            "deriva_de_documento_id=COALESCE(?,deriva_de_documento_id), "
            "identidade_status=COALESCE(?,identidade_status) WHERE id=?",
            (doc.titulo, doc.tipo, doc_hash, len(doc.corpo.split()), meta_json,
             datetime.now().isoformat(timespec="seconds"), obra_id, papel, deriva,
             status_identidade, documento_id),
        )
        status = "atualizado"
        if corpo_igual:
            for parte, vetor in faltam.items():
                if vetor is not None:
                    conn.execute("UPDATE chunks SET embedding_json=? WHERE documento_id=? AND parte=?",
                                 (json.dumps(vetor), documento_id, parte))
            return status
    else:
        cur = conn.execute(
            "INSERT INTO documentos (caminho,titulo,tipo,hash,palavras,meta_json,atualizado_em,"
            "obra_id,papel,deriva_de_documento_id,identidade_status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (str(doc.caminho), doc.titulo, doc.tipo, doc_hash, len(doc.corpo.split()),
             meta_json, datetime.now().isoformat(timespec="seconds"), obra_id,
             papel or ("ficha" if doc.tipo == "ficha" else "outro"), deriva,
             status_identidade or "legado"),
        )
        documento_id = cur.lastrowid
        status = "indexado"
    preparados = iter(vetores) if vetores is not None else None
    (substituir_fn or substituir_chunks_documento)(
        conn, documento_id=documento_id, caminho=str(doc.caminho), titulo=doc.titulo,
        tipo=doc.tipo, chunks=chunks, hash_fn=hash_corpo_indexado,
        embedding_fn=(lambda _: next(preparados)) if preparados is not None else None,
    )
    return status


def inserir_documento_textual(conn: sqlite3.Connection, doc, *, substituir_fn=None,
                             dividir_fn=quebrar_chunks_textuais) -> str:
    """Atualiza texto; mudanças do corpo substituem também vetores obsoletos."""
    if not indexacao_permitida(doc.caminho):
        raise ValueError(f"Texto ainda não aprovado; não é indexado: {doc.caminho}")
    if not descoberta_permitida(doc.caminho):
        raise ValueError(f"Fora dos diretórios documentais autorizados; não é indexado: {doc.caminho}")
    exigir_corpus_na_base_ativa(arquivo_da_conexao(conn), doc.caminho)
    doc_hash = hash_corpo_indexado(doc.corpo)
    existente, anteriores = estado_documento_indexado(conn, doc.caminho)
    validar_identidade_existente(existente, doc.meta)
    corpo_igual = bool(existente and existente["hash"] == doc_hash and anteriores)
    meta = {k: v for k, v in doc.meta.items() if k != ESPACO_VETORIAL_SQLITE}
    meta_anterior = json.loads(existente["meta_json"]) if existente else {}
    espaco = meta_anterior.pop(ESPACO_VETORIAL_SQLITE, None)
    metadados_iguais = bool(
        existente and (existente["titulo"], existente["tipo"], meta_anterior)
        == (doc.titulo, doc.tipo, meta)
        and all(meta.get(campo) is None or existente[campo] == meta[campo]
                for campo in ("obra_id", "papel", "deriva_de_documento_id"))
    )
    if corpo_igual:
        chunks = [linha["texto"] for linha in anteriores]
    elif doc.tipo == "ficha" and (notas := re.search(r"(?m)^## Notas do investigador\s*$", doc.corpo)):
        chunks = [chunk for trecho in (doc.corpo[:notas.start()], doc.corpo[notas.start():])
                  if trecho.strip() for chunk in dividir_fn(trecho)]
    else:
        chunks = dividir_fn(doc.corpo)
    # Mudança do corpo invalida os chunks anteriores e seus vetores regeneráveis.
    if corpo_igual and espaco is not None:
        meta[ESPACO_VETORIAL_SQLITE] = espaco
    from fts_integral_v2 import ativo as integral_ativo
    fts_ausente = bool(not integral_ativo(conn) and anteriores and any(conn.execute(
        "SELECT 1 FROM passagens_fts WHERE rowid=?", (linha["id"],)
    ).fetchone() is None for linha in anteriores))
    if fts_ausente:
        raise RuntimeError("FTS ausente para documento indexado")
    if corpo_igual and metadados_iguais:
        return "pulado"
    conn.execute("SAVEPOINT texto_doc")
    try:
        if estado_documento_indexado(conn, doc.caminho) != (existente, anteriores):
            raise RuntimeError("Documento ou chunks alterados durante a preparação")
        status = persistir_documento_indexado(conn, doc, doc_hash, existente, corpo_igual,
                                              meta, chunks, substituir_fn=substituir_fn)
        conn.execute("RELEASE SAVEPOINT texto_doc")
        return status
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT texto_doc")
        conn.execute("RELEASE SAVEPOINT texto_doc")
        raise


def chunks_indexados(conn: sqlite3.Connection, documento_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, parte, texto, hash, embedding_json FROM chunks WHERE documento_id = ? ORDER BY parte",
        (documento_id,),
    ).fetchall()


# Restrição comum às consultas sobre tabelas históricas de documentos e chunks.
FONTE_APROVADA_SQL = """EXISTS (
    SELECT 1 FROM p6_linhas l JOIN p6_documentos p ON p.doc_uid=l.doc_uid
    WHERE l.documento_id=d.id AND l.papel_linha='atual'
      AND p.natureza='markdown_fonte' AND p.habitual=1 AND p.experimental=0
      AND p.localizacao_estado='presente' AND p.caminho_atual=d.caminho
      AND p.aprovado_sha256=d.hash AND p.estado_sha256=d.hash
      AND d.caminho GLOB 'textos-limpos/*.md' AND d.caminho NOT GLOB 'textos-limpos/*/*'
)"""


def abrir_indice_leitura(db: Path) -> sqlite3.Connection:
    """Abre o índice existente sem criar banco, tabelas ou migrações."""
    db = Path(db).resolve()
    if not db.is_file():
        raise ValueError(f"Índice ausente em {db}. Execute o Arrumar antes de pesquisar.")
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def conectar_sqlite(db_path: Path, *, criar_diretorio: bool = False) -> sqlite3.Connection:
    """Abre conexão SQLite com as configurações operacionais preservadas do Rato."""
    if criar_diretorio:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # Configurar busy_timeout antes de WAL: a negociação de journal_mode=WAL
    # exige lock exclusivo imediato e falharia com o padrão (5000 ms) ou 0 ms.
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def conectar_indice_textual(db_path: Path, *, incluir_aprendizados: bool = True) -> sqlite3.Connection:
    conn = conectar_sqlite(db_path, criar_diretorio=False)
    criar_schema_fts(conn, incluir_aprendizados=incluir_aprendizados)
    return conn


def criar_schema_fts(conn: sqlite3.Connection, *, incluir_aprendizados: bool = False) -> None:
    """Garante o schema base de documentos, chunks, FTS5 e identidade operacional."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS documentos (
            id INTEGER PRIMARY KEY,
            caminho TEXT NOT NULL UNIQUE,
            titulo TEXT NOT NULL,
            tipo TEXT NOT NULL,
            hash TEXT NOT NULL,
            palavras INTEGER NOT NULL,
            meta_json TEXT NOT NULL,
            atualizado_em TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY,
            documento_id INTEGER NOT NULL REFERENCES documentos(id) ON DELETE CASCADE,
            parte INTEGER NOT NULL,
            texto TEXT NOT NULL,
            hash TEXT NOT NULL,
            embedding_json TEXT,
            UNIQUE(documento_id, parte)
        );

        """
    )
    from fts_integral_v2 import ativo as integral_ativo
    if not integral_ativo(conn):
        from fts_passagens import garantir
        garantir(conn)
    if incluir_aprendizados:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS aprendizados (
                id INTEGER PRIMARY KEY,
                texto TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL
            )
            """
        )
    garantir_schema_identidade(conn)


def substituir_chunks_documento(
    conn: sqlite3.Connection,
    *,
    documento_id: int,
    caminho: str,
    titulo: str,
    tipo: str,
    chunks: list[str],
    hash_fn: Callable[[str], str],
    embedding_fn: Callable[[str], list[float] | None] | None = None,
) -> None:
    """Substitui chunks; os gatilhos mantêm o FTS de passagens sincronizado."""
    conn.execute("DELETE FROM chunks WHERE documento_id = ?", (documento_id,))
    for parte, chunk in enumerate(chunks, start=1):
        embedding = embedding_fn(chunk) if embedding_fn is not None else None
        conn.execute(
            """
            INSERT INTO chunks (documento_id, parte, texto, hash, embedding_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                documento_id,
                parte,
                chunk,
                hash_fn(chunk),
                json.dumps(embedding) if embedding else None,
            ),
        )


def podar_indice(conn: sqlite3.Connection, raiz: Path, *,
                 escopo: Callable[[Path], bool] | None = None) -> list[str] | None:
    """Remove do índice ativo as entradas sem documento atual no corpus.

    Quando fornecido, o escopo limita a poda aos caminhos sob gestão do chamador.
    O índice reflete a composição atual da biblioteca: uma linha cujo
    ficheiro deixou de existir, ou cujo caminho está fora do corpus
    (fora de ``config_rato.DIRETORIOS_DOCUMENTAIS``, em subpasta ou por link
    simbólico), deixa de ser
    pesquisável. A identidade e a proveniência continuam no registo P6.
    Recusa-se (devolve None) se ``raiz`` não tiver as pastas do corpus,
    para nunca esvaziar o índice com um volume desmontado ou uma raiz errada.
    Não faz commit: corre na transação do chamador.
    """
    raiz = Path(raiz)
    if not all((raiz / pasta).is_dir() for pasta in PASTAS_DO_CORPUS[:2]):
        return None
    removidos = [(rid, caminho) for rid, caminho in conn.execute("SELECT id, caminho FROM documentos ORDER BY id")
                 if (escopo is None or escopo(Path(caminho)))
                 and not (pertence_ao_corpus(caminho) and ficheiro_regular(raiz, caminho))]
    _eliminar_linhas_indexadas(conn, [rid for rid, _ in removidos])
    return [caminho for _, caminho in removidos]


def _eliminar_linhas_indexadas(conn: sqlite3.Connection, ids: list[int]) -> None:
    """Poda partilhada pelo Arrumar textual e pela invalidação autorizada."""
    for rid in ids:
        conn.execute("DELETE FROM chunks WHERE documento_id = ?", (rid,))
        conn.execute("UPDATE documentos SET deriva_de_documento_id = NULL WHERE deriva_de_documento_id = ?", (rid,))
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'obra_identificadores'").fetchone():
            conn.execute("UPDATE obra_identificadores SET documento_origem_id = NULL WHERE documento_origem_id = ?",
                         (rid,))
        conn.execute("DELETE FROM documentos WHERE id = ?", (rid,))


def podar_caminhos(conn: sqlite3.Connection, caminhos: set[str]) -> list[str]:
    """Poda exatamente as linhas autorizadas, sem afetar outras pendências."""
    linhas = [(rid, caminho) for rid, caminho in conn.execute("SELECT id,caminho FROM documentos ORDER BY id")
              if caminho in caminhos]
    _eliminar_linhas_indexadas(conn, [rid for rid, _ in linhas])
    return [caminho for _, caminho in linhas]
