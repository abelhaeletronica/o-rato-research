"""Identidade operacional e proveniência documental do Rato.

Este módulo não redefine a identidade textual dos chunks legados. A identidade
de obra é um vínculo operacional separado, persistente no SQLite.
"""

from __future__ import annotations

import sqlite3
import uuid
import hashlib
import json
from datetime import datetime
from typing import Any


PAPEIS = {"fonte_original", "fonte_textual", "leitura", "ficha", "outro"}


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def garantir_schema_identidade(conn: sqlite3.Connection) -> None:
    """Cria/estende o schema sem reescrever dados existentes."""
    alteracoes = {
        "obra_id": "ALTER TABLE documentos ADD COLUMN obra_id INTEGER",
        "papel": "ALTER TABLE documentos ADD COLUMN papel TEXT NOT NULL DEFAULT 'outro'",
        "deriva_de_documento_id": "ALTER TABLE documentos ADD COLUMN deriva_de_documento_id INTEGER",
        "identidade_status": "ALTER TABLE documentos ADD COLUMN identidade_status TEXT NOT NULL DEFAULT 'legado'",
    }
    colunas = {row[1] for row in conn.execute("PRAGMA table_info(documentos)")}
    if alteracoes.keys() <= colunas:
        nomes = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE name IN "
            "('obras', 'idx_documentos_obra_id', 'idx_documentos_obra_papel')"
        )}
        if len(nomes) == 3:
            return
    with conn:
        # A inspeção de colunas integra a mesma transação da migração.
        if conn.in_transaction:
            conn.execute("UPDATE documentos SET id = id WHERE 0")
        else:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS obras (
                id INTEGER PRIMARY KEY,
                rato_id TEXT NOT NULL UNIQUE,
                criado_em TEXT NOT NULL,
                atualizado_em TEXT NOT NULL
            )
            """
        )
        colunas = {row[1] for row in conn.execute("PRAGMA table_info(documentos)")}
        for coluna, sql in alteracoes.items():
            if coluna not in colunas:
                conn.execute(sql)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documentos_obra_id ON documentos(obra_id)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documentos_obra_papel ON documentos(obra_id, papel)"
        )


def novo_rato_id() -> str:
    """Gera uma identidade opaca; não depende de caminho ou metadados."""
    return f"rto_{uuid.uuid4().hex}"


def criar_obra(conn: sqlite3.Connection, rato_id: str | None = None, *,
              confirmar: bool = True) -> tuple[int, str]:
    rato_id = rato_id or novo_rato_id()
    agora = _agora()
    cur = conn.execute(
        "INSERT INTO obras (rato_id, criado_em, atualizado_em) VALUES (?, ?, ?)",
        (rato_id, agora, agora),
    )
    if confirmar:
        conn.commit()
    return cur.lastrowid, rato_id


def validar_papel(papel: str | None) -> str:
    papel = papel or "outro"
    if papel not in PAPEIS:
        raise ValueError(f"Papel documental invalido: {papel}")
    return papel


def atualizar_proveniencia_documento(
    conn: sqlite3.Connection,
    documento_id: int,
    *,
    obra_id: int | None = None,
    papel: str | None = None,
    deriva_de_documento_id: int | None = None,
    identidade_status: str | None = None,
) -> None:
    """Atualiza apenas campos de identidade explicitamente fornecidos."""
    validar_papel(papel)
    campos: list[str] = []
    valores: list[Any] = []
    for nome, valor in (
        ("obra_id", obra_id),
        ("papel", papel),
        ("deriva_de_documento_id", deriva_de_documento_id),
        ("identidade_status", identidade_status),
    ):
        if valor is not None:
            campos.append(f"{nome} = ?")
            valores.append(valor)
    if not campos:
        return
    valores.append(documento_id)
    conn.execute(f"UPDATE documentos SET {', '.join(campos)} WHERE id = ?", valores)
    conn.commit()


def mesma_obra_identificada(obra_a: Any, obra_b: Any) -> bool:
    """Exige obra_id não nulo e idêntico para confirmar pertencimento à mesma obra."""
    return obra_a is not None and obra_b is not None and obra_a == obra_b


def resolver_fonte_textual(conn: sqlite3.Connection, documento_id: int) -> dict[str, Any]:
    """Resolve leitura -> deriva_de_documento_id -> fonte_textual.

    Não usa título, stem ou caminho como fallback. Quando a cadeia não existe,
    devolve explicitamente ``fonte não resolvida``.
    """
    leitura = conn.execute(
        "SELECT * FROM documentos WHERE id = ?", (documento_id,)
    ).fetchone()
    if leitura is None or leitura["papel"] != "leitura" or leitura["deriva_de_documento_id"] is None:
        return {"status": "fonte não resolvida", "documento_id": documento_id}
    fonte = conn.execute(
        """
        SELECT * FROM documentos
         WHERE id = ? AND obra_id = ? AND papel = 'fonte_textual'
        """,
        (leitura["deriva_de_documento_id"], leitura["obra_id"]),
    ).fetchone()
    if fonte is None:
        return {"status": "fonte não resolvida", "documento_id": documento_id}
    return {"status": "resolvida", "leitura": dict(leitura), "fonte": dict(fonte)}


def registrar_documento_derivado(
    conn: sqlite3.Connection,
    *,
    caminho: str,
    titulo: str,
    corpo: str | None,
    obra_id: int,
    papel: str,
    deriva_de_documento_id: int,
    meta: dict[str, Any] | None = None,
) -> int:
    """Registra o derivado ou reserva seu ID sem atribuir hash a conteúdo ainda não publicado."""
    papel = validar_papel(papel)
    if papel not in {"leitura", "ficha"}:
        raise ValueError("Documento derivado deve ser leitura ou ficha")
    from config_rato import arquivo_da_conexao, exigir_corpus_na_base_ativa
    exigir_corpus_na_base_ativa(arquivo_da_conexao(conn), caminho, reserva=corpo is None)
    pai = conn.execute(
        "SELECT id, obra_id FROM documentos WHERE id = ?", (deriva_de_documento_id,)
    ).fetchone()
    if pai is None or pai["obra_id"] != obra_id:
        raise ValueError("Derivacao com obra inconsistente ou documento pai inexistente")
    with conn:
        agora = _agora()
        conn.execute(
            """
            INSERT INTO documentos (
                caminho, titulo, tipo, hash, palavras, meta_json, atualizado_em,
                obra_id, papel, deriva_de_documento_id, identidade_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(caminho) DO NOTHING
            """,
            (
                caminho, titulo, "referencia", "" if corpo is None else hashlib.sha256(corpo.encode("utf-8")).hexdigest(),
                0 if corpo is None else len(corpo.split()), json.dumps(meta or {}, ensure_ascii=False), agora,
                obra_id, papel, deriva_de_documento_id, "pendente" if corpo is None else "confirmada",
            ),
        )
        existente = conn.execute(
            "SELECT id, obra_id, deriva_de_documento_id, papel, meta_json FROM documentos WHERE caminho = ?",
            (caminho,),
        ).fetchone()
        if (existente["obra_id"], existente["deriva_de_documento_id"], existente["papel"]) != (
            obra_id, deriva_de_documento_id, papel,
        ):
            raise ValueError("Documento derivado existente possui proveniencia divergente")
        reservado = json.loads(existente["meta_json"] or "{}")
        uid = (meta or {}).get("doc_uid")
        if uid is not None:
            if reservado.get("doc_uid") not in (None, uid):
                raise ValueError("Reserva documental possui doc_uid divergente")
            if reservado.get("doc_uid") is None:
                reservado["doc_uid"] = uid
                conn.execute("UPDATE documentos SET meta_json = ? WHERE id = ?",
                             (json.dumps(reservado, ensure_ascii=False), existente["id"]))
        return existente["id"]


def confirmar_publicacao_derivada(conn, documento_id, publicado, meta):
    """Confirma somente um ficheiro regular material com os bytes publicados."""
    from config_rato import arquivo_da_conexao, exigir_corpus_na_base_ativa, raiz_da_base_ativa
    linha = conn.execute("SELECT caminho FROM documentos WHERE id = ?", (documento_id,)).fetchone()
    if linha is None:
        raise ValueError("Reserva documental inexistente")
    caminho = linha[0]
    exigir_corpus_na_base_ativa(arquivo_da_conexao(conn), caminho)
    raiz = raiz_da_base_ativa(arquivo_da_conexao(conn))
    if raiz is not None and (raiz / caminho).read_bytes() != publicado:
        raise ValueError("Documento material diverge dos bytes preparados")
    conn.execute(
        """
        UPDATE documentos SET titulo = ?, hash = ?, palavras = ?, meta_json = ?,
                              atualizado_em = ?, identidade_status = 'confirmada'
         WHERE id = ?
        """,
        (meta["titulo"], hashlib.sha256(publicado).hexdigest(), len(publicado.decode("utf-8").split()),
         json.dumps(meta, ensure_ascii=False), _agora(), documento_id),
    )
    conn.commit()
