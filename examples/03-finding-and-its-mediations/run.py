#!/usr/bin/env python3
"""Experiment 03: Finding and its mediations (lexical FTS5 vs. simulated vectors)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "rato" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

os.environ.setdefault("RATO_IDIOMA", "en")

import embeddings_store  # noqa: E402
import farejar  # noqa: E402


def _block_network(*_args, **_kwargs):
    raise RuntimeError("Network access is blocked in offline reproducible examples.")


# Synthetic 3D vectors strictly for illustrating geometric cosine ranking:
# axis 0: earthen building / clay; axis 1: collective labor; axis 2: fiscal masonry ledger.
SYNTHETIC_VECTORS = {
    "notes_earth.md": [0.92, 0.35, 0.05],
    "notes_clay_collective.md": [0.85, 0.52, 0.05],
    "notes_masonry_ledger.md": [0.05, 0.10, 0.99],
}
SYNTHETIC_QUERY_VECTOR = [0.90, 0.43, 0.05]


def run_experiment(workdir: Path) -> dict:
    socket.socket.connect = _block_network
    source_root = Path(__file__).resolve().parent / "source"
    textos_dir = workdir / "textos roidos"
    textos_dir.mkdir(parents=True, exist_ok=True)
    for src in sorted(source_root.glob("*.md")):
        shutil.copy2(src, textos_dir / src.name)

    db_path = workdir / "rato" / "biblioteca_referencias.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    emb_dir = workdir / ".embeddings" / "ollama" / "bge-m3"
    emb_dir.mkdir(parents=True, exist_ok=True)

    # 1. Lexical indexing using farejar.cmd_indexar (SQLite FTS5)
    farejar.cmd_indexar(SimpleNamespace(db=db_path, pasta=textos_dir, embedding=""))

    # 2. Populate additive JSONL embeddings store with explicit synthetic vectors
    conn = farejar.conectar(db_path)
    rows = conn.execute(
        "SELECT d.caminho, d.titulo, c.id AS chunk_id, c.parte, c.texto "
        "FROM chunks c JOIN documentos d ON d.id = c.documento_id ORDER BY d.caminho"
    ).fetchall()
    conn.close()

    registros = []
    for row in rows:
        nome_arq = Path(row["caminho"]).name
        vec = SYNTHETIC_VECTORS[nome_arq]
        registros.append({
            "chunk_id": row["chunk_id"],
            "arquivo": nome_arq,
            "caminho": str(textos_dir / nome_arq),
            "titulo": row["titulo"],
            "parte": row["parte"],
            "texto": row["texto"],
            "modelo_embedding": "bge-m3",
            "provedor_embedding": "ollama",
            "proveniencia_vetores": "sintetico_ilustrativo_sem_modelo_real",
            "embedding": vec,
        })
    jsonl_path = emb_dir / "synthetic_fixture.jsonl"
    jsonl_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in registros),
        encoding="utf-8",
    )

    query = "rammed earth"

    # 3. Lexical FTS5 search (tracing SQL executed by farejar.buscar_textual itself)
    conn = farejar.conectar(db_path)
    fts_rows = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    traced_sql: list[str] = []
    conn.set_trace_callback(traced_sql.append)
    try:
        lexical_hits = farejar.buscar_textual(conn, query, limite=5)
    finally:
        conn.set_trace_callback(None)
    fts5_verified = (
        any("chunks_fts MATCH" in sql for sql in traced_sql)
        and not any(" LIKE " in sql.upper() for sql in traced_sql)
    )
    conn.close()

    # 4. Simulated vector search (mocking query embedding call)
    with patch.object(farejar, "gerar_embedding", return_value=SYNTHETIC_QUERY_VECTOR):
        vector_hits = farejar.buscar_semantica_jsonl(
            emb_dir,
            query,
            modelo="bge-m3",
            limite=5,
            provedor="ollama",
        )

    return {
        "query": query,
        "fts5_verified": fts5_verified,
        "fts5_rows": fts_rows,
        "lexical_fts5_hits": [
            {
                "chunk_id": h.get("id") or h.get("chunk_id"),
                "arquivo": Path(h["caminho"]).name,
                "titulo": h["titulo"],
                "score": round(float(h.get("score", 0.0)), 4),
            }
            for h in lexical_hits
        ],
        "simulated_vector_hits": [
            {
                "chunk_id": h.get("chunk_id") or f"{h.get('arquivo') or Path(h['caminho']).name}#p{h.get('parte', 1)}",
                "arquivo": h.get("arquivo") or Path(h["caminho"]).name,
                "titulo": h["titulo"],
                "score": round(float(h.get("score", 0.0)), 4),
            }
            for h in vector_hits
        ],
    }


def validar_criterios(summary: dict) -> bool:
    lex = summary.get("lexical_fts5_hits", [])
    vec = summary.get("simulated_vector_hits", [])
    lex_ids = [h["chunk_id"] for h in lex]
    vec_ids = [h["chunk_id"] for h in vec]
    return (
        summary.get("fts5_verified") is True
        and summary.get("fts5_rows") == 3
        and [h["arquivo"] for h in lex] == ["notes_earth.md"]
        and [h["arquivo"] for h in vec] == ["notes_earth.md", "notes_clay_collective.md", "notes_masonry_ledger.md"]
        and len(lex_ids) == len(set(lex_ids))
        and len(vec_ids) == len(set(vec_ids))
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 03 (offline, simulated vectors).")
    parser.add_argument("--workdir", type=Path, default=None, help="Optional empty or new output directory.")
    args = parser.parse_args()

    if args.workdir:
        if args.workdir.exists() and any(args.workdir.iterdir()):
            raise SystemExit(f"--workdir must be a new or empty directory: {args.workdir}")
        args.workdir.mkdir(parents=True, exist_ok=True)
        summary = run_experiment(args.workdir)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_experiment(Path(tmp))
            print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if validar_criterios(summary) else 1


if __name__ == "__main__":
    raise SystemExit(main())
