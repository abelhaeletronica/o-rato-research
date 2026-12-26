"""FTS textual das passagens, sincronizado com chunks pelo SQLite."""

DDL = (
    """CREATE VIRTUAL TABLE IF NOT EXISTS passagens_fts
       USING fts5(texto)""",
    """CREATE TRIGGER IF NOT EXISTS passagens_fts_insert AFTER INSERT ON chunks BEGIN
       INSERT INTO passagens_fts(rowid,texto) VALUES(new.id,new.texto); END""",
    """CREATE TRIGGER IF NOT EXISTS passagens_fts_delete AFTER DELETE ON chunks BEGIN
       DELETE FROM passagens_fts WHERE rowid=old.id; END""",
    """CREATE TRIGGER IF NOT EXISTS passagens_fts_update AFTER UPDATE OF texto,id ON chunks
       WHEN old.texto IS NOT new.texto OR old.id IS NOT new.id BEGIN
       DELETE FROM passagens_fts WHERE rowid=old.id;
       INSERT INTO passagens_fts(rowid,texto) VALUES(new.id,new.texto); END""",
)


def garantir(conn):
    existente = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='passagens_fts'"
    ).fetchone()
    for sql in DDL:
        conn.execute(sql)
    if not existente:
        conn.execute("INSERT INTO passagens_fts(rowid,texto) SELECT id,texto FROM chunks")


def verificar(conn):
    conn.execute("INSERT INTO passagens_fts(passagens_fts) VALUES('integrity-check')")
    divergentes = conn.execute("""
        SELECT count(*) FROM chunks c LEFT JOIN passagens_fts f ON f.rowid=c.id
        WHERE f.rowid IS NULL OR f.texto IS NOT c.texto
    """).fetchone()[0]
    if divergentes or conn.execute("SELECT count(*) FROM passagens_fts").fetchone()[0] != \
            conn.execute("SELECT count(*) FROM chunks").fetchone()[0]:
        raise RuntimeError("FTS de passagens desalinhado.")
