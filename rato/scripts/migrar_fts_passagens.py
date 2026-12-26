"""Migra o FTS antigo para passagens_fts e remove a tabela antiga após validação."""
import argparse
import sqlite3
from pathlib import Path

from banco_rato import bloqueio_indice
from config_rato import SQLITE_BUSCA_PADRAO
from fts_passagens import garantir, verificar


def migrar(db: Path):
    if not db.is_file():
        raise ValueError("Base inexistente.")
    with bloqueio_indice(db):
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='documentos_fts_versao'").fetchone():
                raise ValueError("Base integral v2 ativa. O índice de passagens não pode ser recriado.")
            antigo = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks_fts'"
            ).fetchone()
            garantir(conn)
            verificar(conn)
            total = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
            if antigo:
                divergentes = conn.execute("""
                    SELECT count(*) FROM chunks c JOIN documentos d ON d.id=c.documento_id
                    LEFT JOIN chunks_fts f ON f.rowid=c.id
                    WHERE f.rowid IS NULL OR f.texto IS NOT c.texto
                       OR f.titulo IS NOT d.titulo OR f.caminho IS NOT d.caminho
                       OR f.tipo IS NOT d.tipo
                """).fetchone()[0]
                orfas = conn.execute("""
                    SELECT count(*) FROM chunks_fts f LEFT JOIN chunks c ON c.id=f.rowid
                    WHERE c.id IS NULL
                """).fetchone()[0]
                if divergentes or orfas:
                    raise RuntimeError(f"FTS antigo divergente: {divergentes} linhas, {orfas} órfãs.")
                conn.execute("DROP TABLE chunks_fts")
            if [r[0] for r in conn.execute("PRAGMA quick_check")] != ["ok"]:
                raise RuntimeError("Verificação SQLite falhou.")
            conn.commit()
            return dict(passagens=total, antigo_removido=bool(antigo))
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


if __name__ == "__main__":
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=SQLITE_BUSCA_PADRAO)
    parser.add_argument("--executar", action="store_true")
    args = parser.parse_args()
    if not args.executar:
        parser.error("Use --executar para migrar e remover o índice antigo.")
    print(json.dumps(migrar(args.db), ensure_ascii=False))
