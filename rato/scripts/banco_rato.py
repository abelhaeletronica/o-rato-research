"""Infraestrutura compartilhada de conexão, schema e indexação SQLite/FTS."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Callable

from identidade_operacional import garantir_schema_identidade


# Metadado operacional reservado. O formato histórico embedding_json continua uma lista.
ESPACO_VETORIAL_SQLITE = "_espaco_vetorial_sqlite"


def chunks_indexados(conn: sqlite3.Connection, documento_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, parte, texto, hash, embedding_json FROM chunks WHERE documento_id = ? ORDER BY parte",
        (documento_id,),
    ).fetchall()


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

        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            titulo,
            caminho,
            tipo,
            texto
        );
        """
    )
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
    """Substitui chunks e entradas FTS5 de um documento mantendo sincronia por rowid."""
    conn.execute("DELETE FROM chunks WHERE documento_id = ?", (documento_id,))
    conn.execute("DELETE FROM chunks_fts WHERE caminho = ?", (caminho,))
    for parte, chunk in enumerate(chunks, start=1):
        embedding = embedding_fn(chunk) if embedding_fn is not None else None
        cur = conn.execute(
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
        conn.execute(
            "INSERT INTO chunks_fts(rowid, titulo, caminho, tipo, texto) VALUES (?, ?, ?, ?, ?)",
            (cur.lastrowid, titulo, caminho, tipo, chunk),
        )


def sincronizar_metadados_fts_documento(
    conn: sqlite3.Connection,
    *,
    documento_id: int,
    titulo: str,
    tipo: str,
) -> None:
    """Atualiza título e tipo no índice FTS5 sem recriar chunks ou embeddings."""
    conn.execute(
        """
        UPDATE chunks_fts
           SET titulo = ?, tipo = ?
         WHERE rowid IN (SELECT id FROM chunks WHERE documento_id = ?)
        """,
        (titulo, tipo, documento_id),
    )
